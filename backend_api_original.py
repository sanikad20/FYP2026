"""
Flask API wrapper for the VJTI Smart Campus Chatbot.
Run this separately: python backend_api.py
Frontend connects to http://localhost:5000/api/chat

Speed improvements:
  Option A — Dual model:
              llama3.2:1b  → Call #1 (routing only — picks tool)   ~0.3-0.5s
              llama3:8b    → Call #2 (SQL generation + final answer) ~3-5s
  Option B — Streaming:
              /api/chat/stream  returns SSE so the user sees
              tokens as they are generated instead of waiting
              for the full response.

Run once before starting:
    ollama pull llama3.2:1b
"""

import os
import sys
import time
import secrets

# Windows UTF-8 stdout/stderr fix for console emojis
if sys.platform == "win32":
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        if hasattr(sys.stderr, "reconfigure"):
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from dotenv import load_dotenv

load_dotenv()
os.environ["USE_TF"] = "0"
os.environ["USE_TORCH"] = "1"
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

import json
import re
import uuid
import networkx as nx
import psycopg2
import psycopg2.extras
import redis
from functools import wraps
from flask import Flask, request, jsonify, Response, stream_with_context, session, send_from_directory
from flask_cors import CORS
from werkzeug.security import generate_password_hash, check_password_hash

try:
    from langchain_ollama import ChatOllama
except ImportError:
    from langchain_community.chat_models import ChatOllama
from langchain_community.embeddings import HuggingFaceEmbeddings
from langchain_community.vectorstores import Chroma
from langchain_community.utilities import SQLDatabase
from langchain_core.messages import HumanMessage, AIMessage, SystemMessage
from navigation import navigation_bp, get_navigation, detect_navigation_intent

# Load environment configuration
load_dotenv()

NAV_IMAGES_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "campus_navigation_images")

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "campus_chat_secret_key_2026_supersecure")
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = os.environ.get("SESSION_COOKIE_SAMESITE", "Lax")
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("SESSION_COOKIE_SECURE", "false").lower() in ("true", "1", "yes")
CORS(app, supports_credentials=True)
app.register_blueprint(navigation_bp)   # registers /api/navigate endpoints

# ── Configuration ──
ROUTING_MODEL  = os.environ.get("ROUTING_MODEL", "llama3.2:1b")   # fast small model — ONLY picks which tool to use
RESPONSE_MODEL = os.environ.get("RESPONSE_MODEL", "llama3")       # full model — writes SQL + generates the final answer
BASE_DIR    = os.path.dirname(os.path.abspath(__file__))
DOCS_FOLDER = os.path.join(BASE_DIR, "campus_documents")

CAMPUS_LOCATIONS = [
    {
        "id": "vjti_campus",
        "name": "VJTI Campus (mapped site reference)",
        "department": "Veermata Jijabhai Technological Institute",
        "latitude": 19.0221717,
        "longitude": 72.8562039,
        "description": "OpenStreetMap campus feature reference point; this is not a building entrance.",
        "aliases": ["vjti", "campus", "college", "veermata jijabhai technological institute"],
        "floor": None,
        "room": None,
        "source": "https://www.openstreetmap.org/way/112781811",
        "verified": True,
    },
]

CAMPUS_LOCATION_DIRECTORY = [
    {
        "id": "directory_main_gate",
        "name": "Main Gate",
        "aliases": ["entrance", "main entrance", "vjti gate", "security gate"],
    },
    {
        "id": "directory_main_building",
        "name": "Main Building",
        "aliases": ["administrative office", "admin office", "principal office"],
    },
    {
        "id": "directory_it_department",
        "name": "IT Department",
        "aliases": ["it dept", "information technology", "computer department", "cs department"],
    },
    {
        "id": "directory_library",
        "name": "Central Library",
        "aliases": ["library", "reading hall"],
    },
    {
        "id": "directory_mechanical",
        "name": "Mechanical Department",
        "aliases": ["mechanical dept", "mech", "workshop"],
    },
    {
        "id": "directory_extc",
        "name": "EXTC Department",
        "aliases": ["extc", "electronics and telecommunication", "electronics and telecom"],
    },
    {
        "id": "directory_canteen",
        "name": "Canteen",
        "aliases": ["cafeteria"],
    },
    {
        "id": "directory_tpo",
        "name": "Training and Placement Office (TPO)",
        "aliases": ["tpo", "placement office", "training and placement office"],
    },
    {
        "id": "directory_room_101",
        "name": "Room 101",
        "aliases": ["101"],
    },
    {
        "id": "directory_room_205",
        "name": "Room 205",
        "aliases": ["205"],
    },
    {
        "id": "directory_computer_lab",
        "name": "Computer Centre Lab",
        "aliases": ["cc lab", "computer center", "computer centre"],
    },
    {
        "id": "directory_seminar_hall",
        "name": "Seminar Hall",
        "aliases": ["it seminar hall"],
    },
]

CAMPUS_BOUNDARY = [
    [19.0196137, 72.8548499],
    [19.0191208, 72.8556099],
    [19.0190582, 72.8557599],
    [19.0190658, 72.8558591],
    [19.0191249, 72.8559372],
    [19.0195900, 72.8561804],
    [19.0213633, 72.8566256],
    [19.0229802, 72.8569773],
    [19.0245647, 72.8570359],
    [19.0243109, 72.8560785],
    [19.0205996, 72.8552594],
    [19.0196137, 72.8548499],
]
CAMPUS_BOUNDARY_SOURCE = "https://www.openstreetmap.org/way/112781811"

def _get_campus_locations():
    """Return the OSM campus reference and administrator-verified database pins."""
    locations = list(CAMPUS_LOCATIONS)
    try:
        with get_db_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS campus_map_locations (
                        id BIGSERIAL PRIMARY KEY,
                        name TEXT NOT NULL,
                        department TEXT,
                        description TEXT,
                        aliases TEXT[] NOT NULL DEFAULT '{}',
                        latitude DOUBLE PRECISION NOT NULL,
                        longitude DOUBLE PRECISION NOT NULL,
                        source TEXT NOT NULL,
                        verified_by TEXT NOT NULL,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )
                """)
                cursor.execute("""
                    SELECT id, name, department, description, aliases, latitude, longitude, source
                    FROM campus_map_locations
                    ORDER BY name
                """)
                for row in cursor.fetchall():
                    locations.append({
                        "id": f"location_{row[0]}",
                        "name": row[1],
                        "department": row[2],
                        "description": row[3],
                        "aliases": row[4] or [],
                        "latitude": row[5],
                        "longitude": row[6],
                        "source": row[7],
                        "verified": True,
                        "floor": None,
                        "room": None,
                    })
    except psycopg2.Error as error:
        app.logger.exception("Could not load verified campus map locations from PostgreSQL")
        raise RuntimeError("Campus map locations could not be loaded from PostgreSQL.") from error
    return locations


def _get_campus_location_suggestions(verified_locations):
    """Return known campus place names that still need verified map pins."""
    verified_terms = {
        _normalize_lookup_text(term)
        for location in verified_locations
        for term in [location["name"], *(location.get("aliases") or [])]
    }
    return [
        {
            **suggestion,
            "description": "Known campus destination; its map pin needs verification.",
            "verified": False,
        }
        for suggestion in CAMPUS_LOCATION_DIRECTORY
        if not any(
            _normalize_lookup_text(term) in verified_terms
            for term in [suggestion["name"], *suggestion["aliases"]]
        )
    ]


CAMPUS_LOCATION_MAP = {location["id"]: location for location in CAMPUS_LOCATIONS}

PATHWAYS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "campus_pathways.json")


def _haversine_distance_m(start, end):
    """Calculate the ground distance between (latitude, longitude) points."""
    from math import asin, cos, radians, sin, sqrt

    lat1, lon1 = map(radians, start)
    lat2, lon2 = map(radians, end)
    lat_delta = lat2 - lat1
    lon_delta = lon2 - lon1
    value = sin(lat_delta / 2) ** 2 + cos(lat1) * cos(lat2) * sin(lon_delta / 2) ** 2
    return 6_371_000 * 2 * asin(sqrt(value))


def _load_pathway_graph():
    """Load manually verified pedestrian paths; no synthetic links are added."""
    with open(PATHWAYS_FILE, encoding="utf-8") as pathways_file:
        data = json.load(pathways_file)

    graph = nx.Graph()
    access_points = data.get("location_access", {})
    for node in data.get("nodes", []):
        node_id = node["id"]
        latitude = float(node["latitude"])
        longitude = float(node["longitude"])
        if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
            raise ValueError(f"Invalid coordinates for campus pathway node {node_id!r}.")
        graph.add_node(node_id, coordinates=[latitude, longitude])

    for edge in data.get("edges", []):
        start_id = edge["from"]
        end_id = edge["to"]
        if start_id not in graph or end_id not in graph:
            raise ValueError(f"Campus pathway edge references an unknown node: {edge!r}.")
        coordinates = edge.get("coordinates", [])
        if len(coordinates) < 2:
            raise ValueError(f"Campus pathway edge needs at least two coordinates: {edge!r}.")
        normalized_coordinates = [
            [float(point[0]), float(point[1])]
            for point in coordinates
        ]
        for latitude, longitude in normalized_coordinates:
            if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
                raise ValueError(f"Invalid pathway geometry coordinates: {edge!r}.")
        start_coordinates = graph.nodes[start_id]["coordinates"]
        end_coordinates = graph.nodes[end_id]["coordinates"]
        if (
            _haversine_distance_m(start_coordinates, normalized_coordinates[0]) > 2
            or _haversine_distance_m(end_coordinates, normalized_coordinates[-1]) > 2
        ):
            raise ValueError(f"Campus pathway geometry must meet its endpoint nodes: {edge!r}.")
        distance = sum(
            _haversine_distance_m(first, second)
            for first, second in zip(normalized_coordinates, normalized_coordinates[1:])
        )
        if distance <= 0:
            raise ValueError(f"Campus pathway edge has no measurable length: {edge!r}.")
        graph.add_edge(
            start_id,
            end_id,
            distance=distance,
            coordinates=normalized_coordinates,
            from_node=start_id,
            to_node=end_id,
        )

    for location_id, node_id in access_points.items():
        if location_id not in CAMPUS_LOCATION_MAP or node_id not in graph:
            raise ValueError(
                f"Campus pathway access point {location_id!r} references an unknown location or node."
            )
    return graph, access_points


CAMPUS_GRAPH, CAMPUS_LOCATION_ACCESS = _load_pathway_graph()

# ── PostgreSQL Database Configuration (Day 3) ──
DB_HOST = os.environ.get("DB_HOST", "localhost")
DB_PORT = os.environ.get("DB_PORT", "5432")
DB_NAME = os.environ.get("DB_NAME", "campus_chat")
DB_USER = os.environ.get("DB_USER", "campus_user")
DB_PASSWORD = os.environ.get("DB_PASSWORD", "")

from sqlalchemy.engine import URL

PG_URI = URL.create(
    drivername="postgresql+psycopg2",
    username=DB_USER,
    password=DB_PASSWORD,
    host=DB_HOST,
    port=int(DB_PORT),
    database=DB_NAME,
)

def get_db_connection():
    """Return a PostgreSQL connection using environment variables."""
    return psycopg2.connect(
        host=DB_HOST,
        port=int(DB_PORT),
        dbname=DB_NAME,
        user=DB_USER,
        password=DB_PASSWORD,
    )

try:
    db = SQLDatabase.from_uri(PG_URI)
    print("🔌 Connected to PostgreSQL (campus_chat) via SQLDatabase")
except Exception as _e:
    print(f"⚠️ Failed to connect to PostgreSQL ({_e}), falling back to SQLite campus.db")
    db = SQLDatabase.from_uri("sqlite:///campus.db")

embeddings = HuggingFaceEmbeddings(model_name="all-MiniLM-L6-v2")
vector_db  = Chroma(persist_directory="./chroma_db", embedding_function=embeddings)

# ── LLMs ──
# routing_llm  : small + fast, temperature=0 for deterministic classification
# response_llm : full model, writes SQL and generates natural language answers
routing_llm  = ChatOllama(model=ROUTING_MODEL,  temperature=0)
response_llm = ChatOllama(model=RESPONSE_MODEL, temperature=0.1)


# ── Tool functions ──────────────────────────────────────────────────────────

def pdf_search(query):
    """Retrieves text from PDFs with an enhanced re-ranker for structural data."""
    print(f"   🔍 Searching PDF Database for: '{query}'...")
    raw_docs = vector_db.similarity_search(query, k=15)

    # Filter: ONLY approved documents and active versions (excludes pending/rejected/superseded)
    approved_docs = []
    for d in raw_docs:
        meta = d.metadata or {}
        approval = meta.get("approval_status")
        is_active = meta.get("is_active")
        # Legacy chunks without approval_status are treated as approved
        if approval is not None and approval != "approved":
            continue
        if is_active is not None and is_active is False:
            continue
        approved_docs.append(d)

    retrieved_sources = list(set([
        os.path.basename(d.metadata.get('source', 'Unknown')) for d in approved_docs
    ]))
    print(f"   📂 Retrieved Chunks from: {retrieved_sources}")

    target_k    = ["TARGET", "B.TECH", "DIPLOMA", "FIRST YEAR", "FY",
                   "EXCLUSIVELY", "SENIOR", "SY", "PG"]
    structure_k = ["FLOOR", "STRUCTURE", "ROOM", "CAPACITY", "OCCUPANCY",
                   "SEATER", "GROUND"]
    fee_k       = ["FEE", "TUITION", "MESS", "PAYMENT", "SBI",
                   "CONTRACTOR", "REFUND", "TFWS"]
    cal_k       = ["CALENDAR", "SCHEDULE", "DATE", "SEMESTER", "EXAM",
                   "ESE", "MST", "CLASSES", "START", "END", "REGISTER",
                   "REGISTRATION", "PORTAL", "WEBSITE", "FEST",
                   "TECHNOVANZA", "PRATIBIMB", "HOLIDAY", "BREAK"]
    placement_k = ["PLACEMENT", "PLACEMENTS", "TPO", "ELIGIBILITY",
                   "RECRUIT", "INTERNSHIP", "OFFER", "CTC"]

    prioritized_docs = []
    other_docs       = []
    q_upper          = query.upper()

    for d in approved_docs:
        content     = d.page_content.upper()
        source_name = os.path.basename(d.metadata.get('source', '')).upper()
        is_priority = False

        if any(k in q_upper for k in target_k) and any(k in content for k in target_k):
            is_priority = True
        elif any(k in q_upper for k in structure_k) and any(k in content for k in structure_k):
            is_priority = True
        elif any(k in q_upper for k in cal_k) and (
            "CALENDAR" in source_name or any(k in content for k in cal_k)
        ):
            is_priority = True
        elif any(k in q_upper for k in fee_k) and (
            "FEES_" in source_name or "REFUND" in source_name
            or any(k in content for k in fee_k)
        ):
            is_priority = True
        elif any(k in q_upper for k in placement_k) and (
            "PLACEMENT" in source_name or any(k in content for k in placement_k)
        ):
            is_priority = True

        if is_priority:
            prioritized_docs.append(d)
        else:
            other_docs.append(d)

    final_docs   = (prioritized_docs + other_docs)[:5]
    context_list = []
    for d in final_docs:
        source = os.path.basename(d.metadata.get('source', 'Unknown File'))
        doc_title = d.metadata.get('title')
        source_url = d.metadata.get('source_url')
        header = f"[OFFICIAL SOURCE: {source}]"
        if doc_title:
            header += f"\n[DOCUMENT TITLE: {doc_title}]"
        if source_url:
            header += f"\n[SOURCE URL: {source_url}]"
        context_list.append(f"{header}\n{d.page_content}")

    return "\n\n---\n\n".join(context_list)


def _extract_sql_from_text(text: str) -> str:
    """
    Robustly extracts a clean SQL SELECT statement from LLM output.
    Handles markdown fences, explanatory text before/after, and multi-line queries.
    """
    # 1. Try to extract from ```sql ... ``` fences first
    fence_match = re.search(r'```(?:sql)?\s*(SELECT[\s\S]+?)```', text, re.IGNORECASE)
    if fence_match:
        return fence_match.group(1).strip()

    # 2. Try to find a raw SELECT statement in the text
    select_match = re.search(r'(SELECT\s[\s\S]+?;)', text, re.IGNORECASE)
    if select_match:
        return select_match.group(1).strip()

    # 3. Find SELECT and take everything from there to end of string (no semicolon)
    select_start = re.search(r'(SELECT\s[\s\S]+)', text, re.IGNORECASE)
    if select_start:
        candidate = select_start.group(1).strip()
        # Cut off at any line that looks like explanation (starts with a letter after a blank line)
        lines = candidate.split('\n')
        sql_lines = []
        for line in lines:
            stripped = line.strip()
            # Stop if we hit an explanation line (not SQL keywords)
            if sql_lines and stripped and not any(
                stripped.upper().startswith(kw) for kw in
                ['SELECT', 'FROM', 'WHERE', 'JOIN', 'LEFT', 'RIGHT', 'INNER',
                'GROUP', 'ORDER', 'HAVING', 'LIMIT', 'AND', 'OR', 'ON',
                'LIKE', 'IN', 'NOT', ')', '(', '--', 'UNION']
            ) and not stripped.startswith(('*', "'", '"', '%')):
                break
            sql_lines.append(line)
        return '\n'.join(sql_lines).strip()

    # 4. Fallback: return the raw text stripped of fences
    cleaned = text.replace("```sql", "").replace("```", "").strip()
    return cleaned


def sql_query(query):
    """Runs a query against the SQL database with robust SQL extraction."""
    print(f"   🗄️  Running SQL Query: {query[:200]}...")
    try:
        clean_query = _extract_sql_from_text(query)
        # Common typo normalization from LLM output.
        clean_query = re.sub(r'\bdesignatioon\b', 'designation', clean_query, flags=re.IGNORECASE)
        clean_query = re.sub(r'\blikee\b', 'LIKE', clean_query, flags=re.IGNORECASE)
        # Schema guardrail: `cutoffs` uses `branch` (not `department`).
        if re.search(r'\bfrom\s+cutoffs\b', clean_query, re.IGNORECASE):
            clean_query = re.sub(r'\bdepartment\b', 'branch', clean_query, flags=re.IGNORECASE)
        print(f"   🗄️  Cleaned SQL: {clean_query[:200]}")
        result = db.run(clean_query)
        return str(result) if result else "No matching records found in SQL."
    except Exception as e:
        return f"SQL Error: {str(e)}"


tools_map = {
    "PDF_Knowledge_Base": pdf_search,
    "Campus_SQL_Data":    sql_query,
    "SQL":                sql_query,
    "PDF":                pdf_search,
}


# ── System prompts ──────────────────────────────────────────────────────────

# ROUTING_SYSTEM: used by llama3.2:1b for Call #1.
# ONLY classifies which tool to use — does NOT write SQL.
# Kept extremely short so the 1B model can follow it reliably.
ROUTING_SYSTEM = """You are a router for the VJTI Campus Assistant.
Your ONLY job: decide which tool to use. Output ONE JSON line. Nothing else.

TOOLS:
- Campus_SQL_Data     : faculty, HOD, programs, intake, cutoffs, percentiles
- PDF_Knowledge_Base  : hostel, Block, PG, fees, calendars, dates, policies, reservation norms, anti-ragging, attendance

OUTPUT FORMAT (copy exactly, fill in the blanks):
{"tool": "Campus_SQL_Data", "query": "short description of what data is needed"}
{"tool": "PDF_Knowledge_Base", "query": "short description of what to look up"}

EXAMPLES:
Q: "What is the intake of B.Tech Computer Engineering?"
A: {"tool": "Campus_SQL_Data", "query": "intake of B.Tech Computer Engineering"}

Q: "List all M.Tech programs and their intakes"
A: {"tool": "Campus_SQL_Data", "query": "all M.Tech programs and intakes"}

Q: "Who is the HOD of IT department?"
A: {"tool": "Campus_SQL_Data", "query": "HOD of IT department"}

Q: "What is Block C hostel structure?"
A: {"tool": "PDF_Knowledge_Base", "query": "Block C hostel structure"}

Q: "When do classes start for FY students?"
A: {"tool": "PDF_Knowledge_Base", "query": "FY class start date"}

Q: "What is the cutoff for Computer Engineering OBC 2024?"
A: {"tool": "Campus_SQL_Data", "query": "cutoff Computer Engineering OBC 2024"}

Respond with ONLY the JSON line, no explanation before or after."""


# SQL_GEN_SYSTEM: used by llama3:8b to write the actual SQL query.
# Separated from routing so the capable model handles all SQL complexity.
SQL_GEN_SYSTEM = """You are a PostgreSQL expert for the VJTI campus database.
Write ONE valid PostgreSQL SELECT query. Output ONLY the raw SQL — no markdown fences, no explanation, no preamble.

DATABASE SCHEMA:
- faculty(name, department, designation, email, aliases)
- cutoffs(year INTEGER, branch TEXT, category TEXT, percentile DOUBLE PRECISION)
- programs(program_name TEXT, level TEXT, department TEXT, intake INTEGER, duration_years INTEGER)

CRITICAL RULES:
1. Use ILIKE '%keyword%' (or LIKE) for string comparisons — NEVER use = for text except level. NEVER use LIKE on integer columns like year (use year = 2024 or year IN (2024, 2025)).
2. NEVER reference columns that do not exist in the table (e.g. cutoffs does NOT have program_name or level).
2. SYNONYM MAPPING:
   - 'IT' or 'Information Technology' → department/branch LIKE '%Information Technology%'
   - 'EXTC' or 'ENTC' or 'Telecom' → LIKE '%Electronics & Telecom%'
   - 'Electronics' (alone, no EXTC/Telecom) → LIKE '%Electronics Engineering%'
   - 'Computer' → LIKE '%Computer%'
   - 'Civil' → LIKE '%Civil%'
   - 'Mechanical' → LIKE '%Mechanical%'
   - 'HOD' / 'Head' / 'Head of Department' → designation LIKE '%HOD%'
   - 'Director' → designation LIKE '%Director%'
   - 'Deputy Director' → designation LIKE '%Deputy Director%'
   - 'Dean' → designation LIKE '%Dean%'
   - 'mail' / 'email' / 'contact' / 'email id' / 'mail id' → email column
   - department aliases:
       * CE/Civil → '%Civil%'
       * CSE/CS/Computer → '%Computer%'
       * IT → '%Information Technology%' OR '%Computer & IT%'
       * EE/Electrical → '%Electrical%'
       * EXTC/ENTC/Telecom → '%Electronics%'
       * Mech/Mechanical → '%Mechanical%'
       * Prod/Production → '%Production%'
       * Textile → '%Textile%'
       * Humanities/Management/HS → '%Humanities%'
       * Structural/ST → '%Structural%'
   - 'email' / 'mail' / 'contact' → email column
    - 'office' / 'room' / 'cabin' in faculty context → return name + email (no cabin column in this schema)
3. programs TABLE:
   - B.Tech → level = 'Undergraduate'
   - M.Tech → level = 'Postgraduate'
   - For intake queries: SELECT program_name, intake FROM programs WHERE ...
   - For ALL M.Tech programs: SELECT program_name, intake FROM programs WHERE level = 'Postgraduate'
4. cutoffs TABLE — CATEGORY CODES (use LIKE):
   - Open/General → LIKE '%OPENS%'
   - OBC → LIKE '%OBCS%'
   - SC → LIKE '%SCS%'
   - ST → LIKE '%STS%'
   - EWS → LIKE '%EWS%'
   - ALWAYS include the category column in SELECT when querying cutoffs.
5. faculty TABLE:
   - HOD query example: SELECT name, email FROM faculty WHERE designation LIKE '%HOD%' AND department LIKE '%Computer%'
    - Director email example: SELECT name, designation, email FROM faculty WHERE designation LIKE '%Director%' ORDER BY CASE WHEN designation LIKE '%Deputy%' THEN 1 ELSE 0 END, name
    - Dean contact example: SELECT name, designation, email FROM faculty WHERE designation LIKE '%Dean%'
   - Cutoff comparison: SELECT year, branch, category, percentile FROM cutoffs WHERE branch LIKE '%Computer%' AND category LIKE '%OPENS%' AND year IN (2024, 2025) ORDER BY year ASC
6. ELIGIBILITY: If user gives a percentile score → SELECT branch, category, percentile FROM cutoffs WHERE percentile <= <score> AND year = 2025
7. COMPARISON QUERIES: For "compare ... between YEAR1 and YEAR2", use IN (year1, year2) and ORDER BY year ASC — ALWAYS include year, branch, and category columns.
8. Output ONLY the SQL query. No text before or after. No semicolons unless at the very end."""


SQL_FIX_SYSTEM = """You repair broken SQLite SELECT queries for this exact schema.
Return ONLY one corrected SQL query.

SCHEMA:
- faculty(name, department, designation, email)
- cutoffs(year, branch, category, percentile)
- programs(program_name, level, department, intake, duration_years)
"""


# RESPONSE_SYSTEM: used by llama3:8b for the final natural language answer.
RESPONSE_SYSTEM = """You are the VJTI Smart Campus Assistant. Answer clearly and helpfully.

CRITICAL RULES:
- If TOOL OUTPUT is provided, base your answer ONLY on that data. Do not guess or use training knowledge.
- If the tool output is empty or says "No matching records", say clearly: "I couldn't find that information in the database. Please verify the department name or try rephrasing."
- For SQL results: present data in a clean, readable format (table or bullet list as appropriate).
- For PDF results: cite the [OFFICIAL SOURCE] at the end of your answer.
- Never mention internal terms such as "TOOL OUTPUT", "router", "SQL error", or "database schema" in the final user-facing response.

SQL DATA RULES:
- Present intake numbers, cutoffs, faculty info exactly as returned — do not modify numbers.
- If multiple rows are returned, list all of them clearly.
- Always mention what the data represents (e.g., "The intake for B.Tech Computer Engineering is 60 students").
- For one value, respond in one concise sentence.
- For multiple rows, write a clean paragraph or sentence list in plain text.
- NEVER use markdown tables, pipe symbols (`|`), or spreadsheet-style formatting.

PDF DATA RULES:
1. BLOCK VERIFICATION: When asked about a specific hostel block, ONLY use data explicitly listed under that block's heading.
2. DO NOT MIX BLOCKS: Never attribute features of one block to another.
3. Cite [OFFICIAL SOURCE] at the end.

HOSTEL QUICK REFERENCE (use only if confirmed by tool output):
- BLOCK C: First-year B.Tech/Diploma. Ground (16 rooms + Mess), 1st floor (32 rooms), 2nd floor (32 rooms). 4 students/room.
- BLOCK D: Intermediate & Senior boys. 4 floors. Mostly 3-seater.
- PG-HOSTEL: Final year & PG. 6 floors. 2 students/room.
- BLOCKS A & B: Girls. 2 floors. 3 girls/room.

CALENDAR / DATES:
- Distinguish FY (First Year) vs SY (Senior Year). Senior Year starts July; First Year starts September.
- ERP Portal for registration: https://erp.vjti.ac.in/

RESERVATION NORMS (use only if confirmed by tool output):
- SC=13%, ST=7%, VJ/DT(A)=3%, NT-B=2.5%, NT-C=3.5%, NT-D=2%, SBC=2%, OBC=19%, EWS=10% (over & above intake).
- Female: 30% within every category (horizontal).
- PwD: 5%. Defense: 5%. Orphan: 1% (Open category only). TFWS: 5% over & above intake.

FEE POLICY:
- Do NOT state specific fee amounts. Inform that fees vary by category (Open/Reserved/TFWS) and direct user to the fee PDF.

EVENTS:
- Technovanza: December/January. Pratibimb: February.

ANTI-RAGGING:
- Step 1: Informal (Warden/Faculty). Step 2: Formal Written (Box/Dr. Gangopadhyay). Step 3: UGC portal. Step 4: Committee Enquiry."""


# ── Redis Session Storage (Day 4) ──
REDIS_HOST = os.environ.get("REDIS_HOST", "localhost")
REDIS_PORT = int(os.environ.get("REDIS_PORT", 6379))
REDIS_DB = int(os.environ.get("REDIS_DB", 0))
SESSION_TTL = int(os.environ.get("SESSION_TTL", 86400))  # 24 hours TTL

class RedisSessionStore:
    """Redis-backed session storage with transparent in-memory fallback."""
    def __init__(self, host="localhost", port=6379, db=0, ttl=86400):
        self.ttl = ttl
        self._memory = {}
        self.use_redis = False
        try:
            self.redis = redis.Redis(host=host, port=port, db=db, socket_timeout=2.0)
            self.redis.ping()
            self.use_redis = True
            print(f"📦 Redis session storage connected (host={host}, port={port}, db={db}, ttl={ttl}s)")
        except Exception as e:
            self.redis = None
            print(f"⚠️ Redis unavailable ({e}). Using in-memory fallback for sessions.")

    def _key(self, session_id):
        return f"campus_chat:session:{session_id}"

    def _serialize_msg(self, msg):
        if isinstance(msg, HumanMessage):
            return {"role": "human", "content": msg.content}
        elif isinstance(msg, AIMessage):
            return {"role": "ai", "content": msg.content}
        elif isinstance(msg, SystemMessage):
            return {"role": "system", "content": msg.content}
        return {"role": "user", "content": str(getattr(msg, "content", msg))}

    def _deserialize_msg(self, data):
        role = data.get("role")
        content = data.get("content", "")
        if role == "human":
            return HumanMessage(content=content)
        elif role == "ai":
            return AIMessage(content=content)
        elif role == "system":
            return SystemMessage(content=content)
        return HumanMessage(content=content)

    def __contains__(self, session_id):
        if self.use_redis:
            try:
                return bool(self.redis.exists(self._key(session_id)))
            except Exception:
                pass
        return session_id in self._memory

    def __getitem__(self, session_id):
        if self.use_redis:
            try:
                raw = self.redis.get(self._key(session_id))
                if raw is not None:
                    items = json.loads(raw.decode("utf-8"))
                    return [self._deserialize_msg(m) for m in items]
            except Exception:
                pass
        return self._memory.get(session_id, [])

    def __setitem__(self, session_id, messages):
        self._memory[session_id] = messages
        if self.use_redis:
            try:
                serialized = [self._serialize_msg(m) for m in messages]
                self.redis.setex(self._key(session_id), self.ttl, json.dumps(serialized))
            except Exception as e:
                print(f"⚠️ Error saving session to Redis: {e}")

    def get(self, session_id, default=None):
        if session_id in self:
            return self[session_id]
        return default

    def pop(self, session_id, default=None):
        val = self.get(session_id, default)
        if session_id in self._memory:
            del self._memory[session_id]
        if self.use_redis:
            try:
                self.redis.delete(self._key(session_id))
            except Exception:
                pass
        return val

    def items(self):
        result = {}
        if self.use_redis:
            try:
                keys = self.redis.keys("campus_chat:session:*")
                for k in keys:
                    sid = k.decode("utf-8").replace("campus_chat:session:", "")
                    result[sid] = self[sid]
            except Exception:
                pass
        for k, v in self._memory.items():
            if k not in result:
                result[k] = v
        return result.items()

sessions = RedisSessionStore(host=REDIS_HOST, port=REDIS_PORT, db=REDIS_DB, ttl=SESSION_TTL)

# ── CacheMind Semantic Cache & Intelligence Layer (Week 2 & Week 3) ──
from cachemind import CacheMind
CACHE_SIMILARITY_THRESHOLD = float(os.environ.get("CACHE_SIMILARITY_THRESHOLD", 0.85))
CACHE_DEFAULT_TTL = int(os.environ.get("CACHE_DEFAULT_TTL", 86400))
CACHE_MAX_ENTRIES = int(os.environ.get("CACHE_MAX_ENTRIES", 1000))
CACHE_WEIGHT_RECENCY = float(os.environ.get("CACHE_WEIGHT_RECENCY", 0.5))
CACHE_WEIGHT_FREQUENCY = float(os.environ.get("CACHE_WEIGHT_FREQUENCY", 0.5))

cachemind = CacheMind(
    redis_client=sessions.redis,
    embedding_model=embeddings,
    threshold=CACHE_SIMILARITY_THRESHOLD,
    default_ttl=CACHE_DEFAULT_TTL,
    max_entries=CACHE_MAX_ENTRIES,
    weight_recency=CACHE_WEIGHT_RECENCY,
    weight_frequency=CACHE_WEIGHT_FREQUENCY,
)

# ── Week 4: Document Lifecycle, Ingestion, Sync & Predictive Prefetching ──────
# role_required is defined later in this file; admin_api uses lazy injection
# so we import the modules here, instantiate services, and call init_admin_api()
# inside an app factory hook to avoid circular references.

from document_manager import DocumentManager
from document_ingestion import DocumentIngestionPipeline
from prefetch_engine import PredictivePrefetchEngine
from sync_service import VJTIWebsiteSyncService
from admin_api import admin_bp, init_admin_api

# DocumentManager – approval lifecycle + ChromaDB metadata sync
document_manager_w4 = DocumentManager(
    db_connection_factory=get_db_connection,
    vector_db=vector_db,
    prefetch_engine=None,   # back-patched after prefetch engine is ready
)

# Ingestion pipeline – PDF validation, extraction, chunking, ChromaDB indexing
ingestion_pipeline_w4 = DocumentIngestionPipeline(
    vector_db=vector_db,
    embeddings=embeddings,
    db_connection_factory=get_db_connection,
)


def _rag_answer_generator(query: str, auth_role: str = "student") -> dict:
    """
    Secure answer generator for the prefetch engine.
    Reuses existing campus navigation, deterministic SQL, and approved-document pdf_search pipelines.
    """
    try:
        nav_intent = detect_navigation_intent(query)
        if nav_intent:
            nav_res = get_navigation(nav_intent[0], nav_intent[1])
            if nav_res and nav_res.get("summary"):
                return {
                    "reply": nav_res["summary"],
                    "navigation": nav_res.get("directions"),
                    "prefetch_source": "navigation",
                }
        direct = (
            _placements_response(query)
            or _campus_location_response(query)
            or _try_cutoffs_response(query)
            or _try_programs_response(query)
        )
        if direct and direct.get("reply"):
            direct["prefetch_source"] = "structured_campus"
            return direct
        result = pdf_search(query)
        if not result or "No matching records" in result:
            return {}
        return {"reply": result, "prefetch_source": "pdf_rag"}
    except Exception as _e:
        print(f"[Prefetch RAG] Error for '{query}': {_e}")
        return {}


# PredictivePrefetchEngine – Markov chain + background ThreadPoolExecutor
prefetch_engine_w4 = PredictivePrefetchEngine(
    cachemind_instance=cachemind,
    db_connection_factory=get_db_connection,
    rag_answer_generator=_rag_answer_generator,
    confidence_threshold=float(os.environ.get("PREFETCH_CONFIDENCE_THRESHOLD", 0.40)),
    prefetch_ttl=int(os.environ.get("PREFETCH_TTL", 86400)),
    max_concurrent=int(os.environ.get("PREFETCH_MAX_CONCURRENT", 2)),
    budget_per_minute=int(os.environ.get("PREFETCH_BUDGET_PER_MINUTE", 20)),
    enabled=True,
)

# Back-patch DocumentManager so approval/archive triggers cache invalidation
document_manager_w4.prefetch_engine = prefetch_engine_w4

# Website sync service – crawls approved VJTI pages for new PDFs
sync_service_w4 = VJTIWebsiteSyncService(
    db_connection_factory=get_db_connection,
    ingestion_pipeline=ingestion_pipeline_w4,
    cachemind_instance=cachemind,
)

print("[Week4] Week 4 services initialized (DocumentManager, IngestionPipeline, PrefetchEngine, SyncService).")
print(f"[Week4] Prefetch engine: enabled={prefetch_engine_w4.enabled}, threshold={prefetch_engine_w4.confidence_threshold}")

# ── Week 5: Evidence Verification & Hallucination Reduction ───────────────────
from evidence_verifier import EvidenceVerifier

evidence_verifier = EvidenceVerifier(verifier_llm=routing_llm)
print(
    f"[Week5] EvidenceVerifier initialized "
    f"(min_support={evidence_verifier.min_support_score}, strict_reject={evidence_verifier.strict_reject})"
)


def _extract_pdf_source(bot_text: str, tool_result: str = "") -> "str | None":
    """Extract PDF filename (supporting spaces) from retrieved source headers or answer text."""
    for text in (tool_result, bot_text):
        if not text:
            continue
        tagged = re.search(r"(?:OFFICIAL SOURCE:\s*|Source:\s*)([^\n\]]+\.pdf)", text, re.IGNORECASE)
        if tagged:
            return os.path.basename(tagged.group(1).strip())
    fallback = re.search(r"([A-Za-z0-9_\-]+\.pdf)", bot_text or "")
    return fallback.group(1) if fallback else None


def _verify_tool_answer(user_message: str, draft_text: str, tool_name: str, tool_result: str) -> "tuple[str, dict]":
    """Run Week 5 evidence verification on tool-backed LLM responses."""
    src_type = "sql" if tool_name in ["Campus_SQL_Data", "SQL"] else "pdf"
    verdict = evidence_verifier.verify(
        query=user_message,
        answer=draft_text,
        evidence_text=str(tool_result or ""),
        source_type=src_type,
    )
    meta = {
        "status": verdict["status"],
        "supported": verdict["supported"],
        "support_score": verdict["support_score"],
        "method": verdict["method"],
        "unsupported_claims": verdict["unsupported_claims"],
    }
    return verdict["final_answer"], meta

# ═════════════════════════════════════════════════════════════════════════════
# INTERCEPT STACK  (evaluated top-to-bottom in _run_routing)
#
#  Layer 0 — _get_serve_pdf()        : serve fee/calendar PDF file directly
#  Layer 1 — _is_forced_pdf()        : force PDF_Knowledge_Base tool
#  Layer 2 — _try_hardcoded_answer() : return known reservation % instantly
#  Layer 3 — routing_llm (Call #1)   : small model picks tool only
#  Layer 4 — response_llm (Call #2)  : full model writes SQL + generates answer
# ═════════════════════════════════════════════════════════════════════════════

# ── Layer 0: Direct PDF serve ─────────────────────────────────────────────────

# ── Calendar detection ──
# Instead of exact multi-word phrases, we use TWO independent keyword sets.
# If the message contains at least one word from EACH set → it's a calendar query.
# This handles typos ("calender"), alternate word order, and synonym phrasings.

# Set A: words that signal the user wants a timetable / schedule document
_CAL_SIGNAL_WORDS = {
    # direct names
    "calendar", "calender",          # common typo
    # schedule synonyms
    "schedule", "timetable", "time-table",
    # date-related intents
    "dates", "important dates",
    # specific exam/event keywords that alone imply calendar context
    "mst", "ese", "exam date", "exam dates",
    "holiday", "holidays",
    "orientation",
    # class/lecture timing questions
    "class", "classes", "lecture", "lectures",
}

# Set B: words that signal a calendar SCOPE (what kind of calendar)
# If none of these are present we still serve the default calendar.
_CAL_SCOPE_WORDS = {
    # document-level scope
    "academic", "semester", "odd semester", "even semester",
    # action words that imply wanting a document
    "show", "give", "get", "send", "share", "display", "open",
    "see", "view", "check", "find", "want", "need",
    # time-intent words
    "when", "start", "end", "begin", "commence",
    "last date", "registration", "register",
    # schedule/timetable alone are strong enough scope signals
    "schedule", "timetable", "time-table",
    # year/level markers are also scope signals
    "first year", "second year", "third year", "fourth year",
    "fy", "sy", "ty", "be", "fresher", "freshman", "senior",
    "diploma", "mtech", "m.tech", "mca", "phd",
}

# Fee detection — same two-set approach
_FEE_SIGNAL_WORDS = {
    "fee", "fees", "tuition", "payment", "charges", "cost",
    "annual", "semester fee", "development fee", "mess fee",
    "hostel fee", "how much",
}
_FEE_SCOPE_WORDS = {
    "show", "give", "get", "send", "share", "display", "open",
    "see", "view", "check", "find", "want", "need",
    "structure", "details", "breakdown", "amount",
    "for", "of", "what", "total",
}

# Reservation-category phrasing should not be treated as fee/calendar intent.
_RESERVATION_QUERY_WORDS = {
    "reservation", "reserve", "reserved", "quota", "category",
    "sc", "st", "obc", "ews", "nt-b", "nt-c", "nt-d", "sbc", "vj", "tfws",
    "pwd", "female", "defense", "defence", "orphan",
}


def _has_term(msg: str, term: str) -> bool:
    """Whole-term matcher to avoid accidental substring hits (e.g. 'ese' in 'reserved')."""
    pattern = r'(?<!\w)' + re.escape(term.lower()) + r'(?!\w)'
    return re.search(pattern, msg.lower()) is not None


def _has_any_term(msg: str, terms) -> bool:
    return any(_has_term(msg, t) for t in terms)


def _is_calendar_query(msg: str) -> bool:
    """
    Returns True if the message is asking for a calendar/schedule PDF.
    Matches on: any calendar-signal word AND any scope word,
    OR any direct single-word trigger that alone is sufficient.
    """
    # Single-word triggers that are unambiguous on their own
    SOLO_TRIGGERS = {"mst", "ese"}
    if _has_any_term(msg, SOLO_TRIGGERS):
        return True
    has_signal = _has_any_term(msg, _CAL_SIGNAL_WORDS)
    has_scope  = _has_any_term(msg, _CAL_SCOPE_WORDS)
    return has_signal and has_scope


def _is_fee_query(msg: str) -> bool:
    """Returns True if the message is asking for a fee structure PDF."""
    if _has_any_term(msg, _RESERVATION_QUERY_WORDS):
        return False
    has_signal = _has_any_term(msg, _FEE_SIGNAL_WORDS)
    has_scope  = _has_any_term(msg, _FEE_SCOPE_WORDS)
    return has_signal and has_scope


# File routing: ordered list of (keyword_set, filename).
# First match wins. Keywords checked against the lowercased message.
FEE_FILE_ROUTING = [
    ({"working professional", "wp", "weekend"},       "Fees_Working_Professionals_UG_PG_2025_26.pdf"),
    ({"hostel fee", "hostel fees", "hostel"},         "Fees_Hostel_FY_and_Lateral_Entry_2025_26.pdf"),
    ({"lateral", "direct second year", "dsy"},        "Fees_BTech_Direct_Second_Year_Lateral_2025_26.pdf"),
    ({"sy", "second year", "third year", "mtech",
      "m.tech"},                                      "Fees_SY_Onwards_BTech_MTech_MCA_PhD_2025_26.pdf"),
    ({"fy", "first year", "mca", "phd"},              "Fees_FY_BTech_MTech_MCA_PhD_2025_26.pdf"),
]

CALENDAR_FILE_ROUTING = [
    ({"diploma"},                                                  "Calendar_Diploma_2025_26.pdf"),
    ({"working professional", "wp", "dsy"},                        "Calendar_DSY_WP_BTech_MTech_2025_26.pdf"),
    ({"fy", "first year", "first-year", "1st year", "fresher",
      "freshman", "frm", "fy student"},                            "Calendar_FY_BTech_MCA_MTech_PhD_2025_26.pdf"),
    ({"sy", "second year", "sy onwards", "senior",
      "third year", "fourth year", "ty", "be"},                    "Calendar_SY_Onwards_BTech_MCA_MTech_PhD_2025_26.pdf"),
]


def _get_serve_pdf(user_message: str) -> "tuple[str, str] | None":
    msg = user_message.lower()

    # ── Fee check ──
    if _is_fee_query(msg):
        for keywords, filename in FEE_FILE_ROUTING:
            if _has_any_term(msg, keywords):
                return (filename,
                        "Here is the relevant fee structure PDF. Fees vary by program and "
                        "category (Open/Reserved/TFWS) — please check the applicable section.")
        return ("Fees_FY_BTech_MTech_MCA_PhD_2025_26.pdf",
                "Here is the fee structure PDF. If you need a different program's fees "
                "(SY/MTech/WP/Hostel), please specify.")

    # ── Calendar check ──
    if _is_calendar_query(msg):
        for keywords, filename in CALENDAR_FILE_ROUTING:
            if _has_any_term(msg, keywords):
                return (filename,
                        "Here is the academic calendar PDF. Check the relevant semester "
                        "section for exact dates.")
        return ("Calendar_SY_Onwards_BTech_MCA_MTech_PhD_2025_26.pdf",
                "Here is the academic calendar PDF. If you need a different program's "
                "calendar (FY/Diploma/WP), please specify.")

    return None


# ── Layer 1: Forced PDF routing ───────────────────────────────────────────────
PDF_FORCE_KEYWORDS = {
    "reservation", "quota", "reserve", "reserved",
    "hostel" , "Block", "PG-Block",
    "non-creamy", "non creamy", "creamy layer",
    "tfws", "tuition fee waiver", "fee waiver",
    "domicile", "pwd quota", "disability quota", "benchmark disability",
    "defense quota", "defence quota", "def-1", "def-2", "def-3",
    "ex-service", "orphan reservation",
    "all india quota", "ai quota", "jee main quota",
    "constitutional reservation", "inter-se-merit",
    "conversion rule", "seat conversion",
    "cap round", "freeze", "float", "betterment",
    "anti-ragging", "anti ragging", "ragging",
    "attendance rule", "attendance policy",
    "placement", "placements", "placement policy", "placement eligibility",
}


def _is_forced_pdf(user_message: str) -> bool:
    return any(kw in user_message.lower() for kw in PDF_FORCE_KEYWORDS)


# ── Layer 2: Hardcoded reservation facts ─────────────────────────────────────
RESERVATION_FACTS = {
    "sc":      ("SC (Scheduled Castes)",                       "13%",   "of total sanctioned intake. Maharashtra domicile required."),
    "st":      ("ST (Scheduled Tribes)",                       "7%",    "of total sanctioned intake. Maharashtra domicile required."),
    "vj":      ("VJ/DT-A (Vimukta Jati / Denotified Tribes)", "3%",    "of total sanctioned intake. Non-Creamy Layer certificate required."),
    "nt-b":    ("NT-B (Nomadic Tribes B)",                     "2.5%",  "of total sanctioned intake. Non-Creamy Layer certificate required."),
    "nt-c":    ("NT-C (Nomadic Tribes C)",                     "3.5%",  "of total sanctioned intake. Non-Creamy Layer certificate required."),
    "nt-d":    ("NT-D (Nomadic Tribes D)",                     "2%",    "of total sanctioned intake. Non-Creamy Layer certificate required."),
    "sbc":     ("SBC (Special Backward Class)",                "2%",    "of total sanctioned intake. Non-Creamy Layer certificate required."),
    "obc":     ("OBC (Other Backward Classes)",                "19%",   "of total sanctioned intake. Non-Creamy Layer certificate required."),
    "ews":     ("EWS (Economically Weaker Section)",           "10%",   "OVER AND ABOVE sanctioned intake. Maharashtra domicile required."),
    "tfws":    ("TFWS (Tuition Fee Waiver Scheme)",            "5%",    "over and above intake. Family income < ₹8 LPA. Tuition fee only — development fees still apply."),
    "pwd":     ("PwD (Persons with Disability)",               "5%",    "of total intake. Minimum 40% disability. Horizontal reservation."),
    "defense": ("Defense Quota",                               "5%",    "for children of ex-service (Def-1), active service (Def-2), active personnel transferred to MH (Def-3). Parent must be Maharashtra domicile."),
    "orphan":  ("Orphan Reservation",                          "1%",    "within the Open category only."),
    "female":  ("Female Reservation",                          "30%",   "WITHIN every category (horizontal). Vacant female seats go to males of the SAME category."),
}

_CATEGORY_TRIGGERS = {
    "nt-c": "nt-c", "ntc": "nt-c", "nt c": "nt-c",
    "nt-b": "nt-b", "ntb": "nt-b", "nt b": "nt-b",
    "nt-d": "nt-d", "ntd": "nt-d", "nt d": "nt-d",
    "obc": "obc", "other backward class": "obc",
    "scheduled caste": "sc", "scheduled tribe": "st",
    "ews": "ews", "economically weaker": "ews",
    "sbc": "sbc", "special backward class": "sbc",
    "vj/dt": "vj", "vimukta": "vj", "denotified": "vj",
    "tfws": "tfws", "fee waiver": "tfws",
    "pwd": "pwd", "persons with disability": "pwd",
    "defense quota": "defense", "defence quota": "defense",
    "orphan": "orphan",
    "female reservation": "female", "women reservation": "female",
}

_DISQUALIFYING_TERMS = {
    "percentile", "cutoff", "cut-off", "cleared", "eligible", "get admission",
    "which branch", "what branch", "branch can", "can i get",
    "floor", "block", "hostel", "room", "intake", "seats available",
    "program", "faculty", "hod", "professor", "course", "score", "rank", "marks",
}


def _try_hardcoded_answer(user_message: str) -> "str | None":
    msg_lower = user_message.lower()
    if any(t in msg_lower for t in _DISQUALIFYING_TERMS):
        return None
    MUST_HAVE = [
        "percentage", "percent", "% reserved", "how much is reserved",
        "how much", "what is the reservation", "reserved for me",
        "quota for", "reservation for", "what percentage",
        "what percent", "belong to", "what is reserved",
    ]
    if not any(t in msg_lower for t in MUST_HAVE):
        return None
    matched_key = None
    for trigger, key in _CATEGORY_TRIGGERS.items():
        if trigger in msg_lower:
            matched_key = key
            break
    if matched_key and matched_key in RESERVATION_FACTS:
        name, pct, detail = RESERVATION_FACTS[matched_key]
        return (
            f"**{name}: {pct}** {detail}\n\n"
            f"*(Source: Reservation_Norms.pdf — VJTI Admission Reservation Norms & Quota System 2025-26)*"
        )
    return None


# ── _build_final_task_note ────────────────────────────────────────────────────
def _build_final_task_note(tool_name: str, user_message: str) -> str:
    """Returns context-sensitive grounding instruction for the response model."""
    if tool_name in ["Campus_SQL_Data", "SQL"]:
        return (
            "Use a professional tone. For single values, give one direct sentence. "
            "For multi-row SQL results, write a plain paragraph or sentence list (no table). "
            "Never use pipe symbols or markdown table format. "
            "Do not mention internal processing text (like TOOL OUTPUT or SQL errors). "
            "If rows are present, do not claim data is unavailable."
        )

    u_q_l = user_message.lower()

    if _is_forced_pdf(user_message):
        return (
            "ABSOLUTE NUMBER LOCK: You MUST copy the EXACT percentage figures from the "
            "RETRIEVED DOCUMENT CONTENT above. DO NOT add, subtract, round, or compute "
            "any numbers. DO NOT use your training knowledge. "
            "If you see 'OBC: 19%' in the text, you say 19%. "
            "If a specific figure is NOT present in the document, say 'I don't have that info'. "
            "Cite [OFFICIAL SOURCE] at the end."
        )
    if any(k in u_q_l for k in ["hostel", "block", "room", "stay"]):
        return "STRICT NUMERICAL ACCURACY: Identify specific room counts for EACH floor from the text. Cite the source."
    elif "technovanza" in u_q_l or "pratibimb" in u_q_l:
        return (
            "ABSOLUTE GROUNDING: Only report Technovanza as Dec/Jan and Pratibimb as Feb IF found in the text. "
            "If the text says otherwise, follow the text. If not in text, say you don't know. DO NOT use external knowledge."
        )
    elif any(k in u_q_l for k in ["calendar", "date", "semester", "register", "portal"]):
        return (
            "STRICT DATE ACCURACY: Only report dates explicitly found in the TOOL OUTPUT. "
            "If Even Semester registration dates aren't there, say you don't have that info. "
            "Cite the source and URL (https://erp.vjti.ac.in/)."
        )
    return "STRICT GROUNDING: Answer based solely on the tool output."


# ── Shared trim helper ────────────────────────────────────────────────────────
def _trim_history(session_id: str, chat_history: list):
    """Keep sliding window at max 20 messages and persist to session store."""
    if len(chat_history) > 20:
        chat_history = chat_history[-10:]
    sessions[session_id] = chat_history


# ── SQL generation by response_llm ───────────────────────────────────────────
def _generate_sql(user_message: str, intent_hint: str) -> str:
    """
    Uses response_llm (llama3:8b) to write the SQL query.
    Returns a clean SQL string ready to pass to db.run().
    """
    sql_prompt = (
        f"User question: \"{user_message}\"\n"
        f"Intent hint from router: {intent_hint}\n\n"
        f"Write the PostgreSQL query now:"
    )
    print(f"   ✍️  Asking {RESPONSE_MODEL} to write SQL...")
    sql_response = response_llm.invoke([
        SystemMessage(content=SQL_GEN_SYSTEM),
        HumanMessage(content=sql_prompt)
    ])
    raw_sql = sql_response.content.strip()
    print(f"   📝 Raw SQL from {RESPONSE_MODEL}: {raw_sql[:300]}")
    clean_sql = _extract_sql_from_text(raw_sql)
    clean_sql = _sanitize_faculty_role_sql(user_message, clean_sql)
    print(f"   ✅ Extracted SQL: {clean_sql[:300]}")
    return clean_sql


def _sanitize_faculty_role_sql(user_message: str, sql_text: str) -> str:
    """For role-only faculty queries, remove accidental department filters from generated SQL."""
    msg_lower = f" {user_message.lower()} "
    sql = sql_text

    is_faculty_sql = re.search(r'\bfrom\s+faculty\b', sql, re.IGNORECASE) is not None
    asks_role = any(k in msg_lower for k in [" director", " dean", " hod", "head of department", "head "])
    has_explicit_dept = any(
        k in msg_lower
        for k in [
            " civil", " computer", " information technology", " it ", " electrical", " electronics",
            " extc", " entc", " telecom", " mechanical", " production", " textile", " humanities", " structural"
        ]
    )

    if not (is_faculty_sql and asks_role and not has_explicit_dept):
        return sql

    # Remove accidental department predicates when the user did not ask for a department.
    sql = re.sub(r"\s+AND\s+department\s+LIKE\s+'[^']*'", "", sql, flags=re.IGNORECASE)
    sql = re.sub(r"department\s+LIKE\s+'[^']*'\s+AND\s+", "", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\bWHERE\s*\)", "WHERE 1=1)", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\bWHERE\s*$", "", sql, flags=re.IGNORECASE)
    return sql


def _fix_sql(user_message: str, bad_sql: str, sql_error: str) -> str:
    """Attempt one SQL repair pass using the worker model and DB error context."""
    fix_prompt = (
        f"User question: \"{user_message}\"\n"
        f"Broken SQL:\n{bad_sql}\n\n"
        f"SQLite error:\n{sql_error}\n\n"
        "Return ONLY corrected SQL for the schema."
    )
    fix_response = response_llm.invoke([
        SystemMessage(content=SQL_FIX_SYSTEM),
        HumanMessage(content=fix_prompt)
    ])
    repaired = _extract_sql_from_text(fix_response.content.strip())
    print(f"   🛠️  Repaired SQL: {repaired[:300]}")
    return repaired


def _run_sql_with_repair(user_message: str, sql_text: str) -> tuple[str, str]:
    """Executes SQL once, then retries once with repaired SQL if needed."""
    result = tools_map["Campus_SQL_Data"](sql_text)
    final_sql = sql_text

    if isinstance(result, str) and result.startswith("SQL Error:"):
        repaired_sql = _fix_sql(user_message, sql_text, result)
        retry_result = tools_map["Campus_SQL_Data"](repaired_sql)
        if not (isinstance(retry_result, str) and retry_result.startswith("SQL Error:")):
            return retry_result, repaired_sql
        return retry_result, repaired_sql

    return result, final_sql


def _dept_patterns_for_query(msg_lower: str) -> list[str]:
    """Returns SQL LIKE patterns for detected department aliases in user query."""
    patterns = []

    alias_map = {
        "Civil": [" civil", "civil engineering", " ce "],
        "Computer": ["computer", " cse", " cs "],
        "Information Technology": [" information technology", " it ", " it department"],
        "Electrical": ["electrical", " ee "],
        "Electronics": ["extc", "entc", "telecom", "electronics"],
        "Mechanical": ["mechanical", " mech"],
        "Production": ["production", " prod "],
        "Textile": ["textile"],
        "Humanities": ["humanities", "management", " hs "],
        "Structural": ["structural", " st "],
    }

    padded = f" {msg_lower} "
    for pattern, keys in alias_map.items():
        if any(k in padded for k in keys):
            patterns.append(pattern)
    return patterns


def _try_faculty_directory_rows(user_message: str) -> "tuple[str | None, list[dict]]":
    """Direct faculty directory resolver returning (summary_text, structured_rows)."""
    msg_lower = user_message.lower().strip()

    if any(k in msg_lower for k in ["director", "dean", "hod", "head of department", "email", "mail", "contact"]):
        return None, []

    name_match = re.search(r"\b(?:find|search|who is)\s+faculty(?:\s+named)?\s+([a-z.\s]{2,40})", msg_lower)
    if not name_match:
        name_match = re.search(r"\bfaculty\s+named\s+([a-z.\s]{2,40})", msg_lower)
    if name_match:
        search_name = name_match.group(1).strip(" ?.!," )
        if search_name and search_name not in {"in", "of", "from", "all"}:
            conn = None
            try:
                conn = get_db_connection()
                cur = conn.cursor()
                term = f"%{search_name}%"
                cur.execute(
                    "SELECT name, department, designation, email FROM faculty "
                    "WHERE name ILIKE %s OR aliases ILIKE %s ORDER BY name LIMIT 10;",
                    (term, term),
                )
                rows = cur.fetchall()
                cur.close()
            except Exception as e:
                print(f"Error searching faculty by name in PG: {e}")
                rows = []
            finally:
                if conn:
                    conn.close()
            if rows:
                structured = [
                    {"name": n, "department": d, "designation": des, "email": em}
                    for n, d, des, em in rows
                ]
                parts = [f"{n} ({des}, {d} — {em})" for n, d, des, em in rows]
                return "Matching faculty records: " + "; ".join(parts) + ".", structured
            return f"I couldn't find any faculty member matching '{search_name}' in the campus database.", []

    dept_patterns = _dept_patterns_for_query(msg_lower)
    asks_directory = any(
        k in msg_lower
        for k in [
            "all faculty",
            "faculty of",
            "faculty in",
            "faculty from",
            "faculty members",
            "names and department",
            "name and department",
            "list faculty",
            "tell me all the faculty",
            "tell me the faculty",
            "show faculty",
        ]
    ) or ("faculty" in msg_lower and bool(dept_patterns))
    if not asks_directory:
        return None, []

    where_sql = ""
    params: list[str] = []
    if dept_patterns:
        dept_clauses = []
        for pat in dept_patterns:
            dept_clauses.append("department ILIKE %s")
            params.append(f"%{pat}%")
        where_sql = " WHERE " + " OR ".join(dept_clauses)

    sql = (
        "SELECT name, department, designation, email "
        "FROM faculty"
        f"{where_sql} "
        "ORDER BY department, name"
    )

    conn = None
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute(sql, params)
        rows = cur.fetchall()
        cur.close()
    except Exception as e:
        print(f"Error querying faculty directory in PG: {e}")
        return None, []
    finally:
        if conn:
            conn.close()

    if not rows:
        return None, []

    structured = [
        {"name": name, "department": department, "designation": designation, "email": email}
        for name, department, designation, email in rows
    ]
    parts = [f"{name} — {department}" for name, department, _, _ in rows]
    if len(parts) == 1:
        return f"The faculty member is {parts[0]}.", structured
    return "Here are the faculty members and departments: " + "; ".join(parts) + ".", structured


def _try_faculty_directory_answer(user_message: str) -> str | None:
    """Direct faculty directory resolver for listing/searching faculty names and departments."""
    text, _ = _try_faculty_directory_rows(user_message)
    return text


def _try_faculty_contact_answer(user_message: str) -> str | None:
    """Direct faculty contact resolver for role/name email queries (LLM bypass)."""
    msg_lower = user_message.lower().strip()
    asks_contact = any(k in msg_lower for k in ["mail", "email", "contact", "email id", "mail id"])
    is_role_query = any(k in msg_lower for k in ["director", "dean", "hod", "head of department", "prof"])
    dept_patterns = _dept_patterns_for_query(msg_lower)
    if not (is_role_query or (asks_contact and dept_patterns)):
        return None

    where_clauses = []
    params: list[str] = []

    # Role filters
    if "deputy director" in msg_lower:
        where_clauses.append("designation ILIKE %s")
        params.append("%Deputy Director%")
    elif "director" in msg_lower:
        where_clauses.append("designation ILIKE %s")
        params.append("%Director%")

    if "dean" in msg_lower:
        where_clauses.append("designation ILIKE %s")
        params.append("%Dean%")

    if any(k in msg_lower for k in ["hod", "head of department", "head "]):
        where_clauses.append("designation ILIKE %s")
        params.append("%HOD%")

    if dept_patterns:
        dept_sub = []
        for pat in dept_patterns:
            dept_sub.append("department ILIKE %s")
            params.append(f"%{pat}%")
        where_clauses.append("(" + " OR ".join(dept_sub) + ")")

    where_sql = " WHERE " + " AND ".join(where_clauses) if where_clauses else ""
    sql = (
        "SELECT name, designation, email "
        "FROM faculty"
        f"{where_sql} "
        "ORDER BY "
        "CASE WHEN designation ILIKE '%%Director%%' THEN 0 "
        "WHEN designation ILIKE '%%Dean%%' THEN 1 "
        "WHEN designation ILIKE '%%HOD%%' THEN 2 ELSE 3 END, "
        "name"
    )

    conn = None
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute(sql, params)
        rows = cur.fetchall()
        cur.close()
    except Exception as e:
        print(f"Error querying faculty contact in PG: {e}")
        return None
    finally:
        if conn:
            conn.close()

    if not rows:
        return None

    # Keep response concise and paragraph-style.
    if len(rows) == 1:
        name, designation, email = rows[0]
        return f"The email for {designation} {name} is {email}."

    parts = []
    for name, designation, email in rows[:6]:
        parts.append(f"{designation} {name}: {email}")
    return "Here are the relevant faculty contacts: " + "; ".join(parts) + "."


def _table_to_paragraph(text: str) -> str:
    """Converts markdown table output into plain paragraph text."""
    lines = [ln.strip() for ln in text.splitlines()]
    table_start = -1
    for i in range(len(lines) - 1):
        if '|' in lines[i] and re.search(r'^\|?\s*:?-{3,}', lines[i + 1].replace(' ', '')):
            table_start = i
            break

    if table_start == -1:
        return text

    header_line = lines[table_start].strip().strip('|')
    headers = [h.strip() for h in header_line.split('|') if h.strip()]
    if not headers:
        return text

    row_items = []
    i = table_start + 2
    while i < len(lines):
        row = lines[i]
        if '|' not in row or not row:
            break
        cols = [c.strip() for c in row.strip('|').split('|')]
        if len(cols) < len(headers):
            break
        pairs = []
        for idx, head in enumerate(headers):
            value = cols[idx].strip()
            if value:
                pairs.append(f"{head}: {value}")
        if pairs:
            row_items.append('; '.join(pairs))
        i += 1

    if not row_items:
        return text.replace('|', ' ')

    prefix = "Here are the details: "
    paragraph = prefix + "; ".join(row_items) + "."

    before = "\n".join([ln for ln in lines[:table_start] if ln])
    after = "\n".join([ln for ln in lines[i:] if ln])
    merged_parts = [part for part in [before, paragraph, after] if part]
    return "\n\n".join(merged_parts)


def _sanitize_response_style(text: str) -> str:
    """Final style sanitizer to avoid markdown table output in user-facing responses."""
    cleaned = _table_to_paragraph(text)
    if '|' in cleaned and re.search(r'^\s*\|', cleaned, re.MULTILINE):
        cleaned = cleaned.replace('|', ' ')
    return cleaned

# add this near your other helpers (for example after _generate_sql)

def _build_nav_image_url(filename: str | None) -> "str | None":
    if not filename:
        return None
    safe = str(filename).strip().lstrip("/")
    return f"/nav-images/{safe}"


def _attach_image_urls(directions: dict | None) -> dict | None:
    if not directions:
        return None
    for step in directions.get("steps", []):
        step["image_url"] = _build_nav_image_url(step.get("image"))
    return directions


def _creator_response(user_message: str) -> str | None:
    """Returns a fixed creator response when asked about who made the chatbot."""
    msg = user_message.lower()
    triggers = [
        "who created", "who made", "who built", "who developed", "who designed",
        "who authored", "who coded", "creator", "created by", "made by",
        "developed by", "built by", "author",
    ]
    if any(t in msg for t in triggers) and any(k in msg for k in ["you", "this", "chatbot", "bot", "assistant"]):
        return (
            "This chatbot was created by Puru Brahmankar and Pratik Bhalekar "
            "(2026 batch) under the guidance of Dr. G. M. Galshetwar."
        )
    return None

# ── Core shared logic ─────────────────────────────────────────────────────────
def _run_routing(user_message: str, chat_history: list):

    creator_reply = _creator_response(user_message)
    if creator_reply:
        return ("direct", creator_reply, None)
    
    # ── Navigation intercept (before all other layers) ──
    nav_intent = detect_navigation_intent(user_message)
    if nav_intent:
        origin, destination = nav_intent
        result = get_navigation(origin, destination)
        result["directions"] = _attach_image_urls(result.get("directions"))
        return ("navigation", result, None)
    
    """
    Runs Layers 0-4 and returns either:
      ("serve_pdf",  pdf_filename, friendly_msg)  — direct PDF serve
      ("hardcoded",  answer_text,  source_file)   — hardcoded fact
      ("tool",       tool_name,    query_arg)      — tool to execute
      ("direct",     answer_text,  None)           — direct LLM answer (no tool)
    """
    # Layer 0: Direct PDF file serving
    serve = _get_serve_pdf(user_message)
    if serve:
        return ("serve_pdf", serve[0], serve[1])

    # Layer 2: Hardcoded reservation answers
    hardcoded = _try_hardcoded_answer(user_message)
    if hardcoded:
        return ("hardcoded", hardcoded, "Reservation_Norms.pdf")

    # Layer 2.5: Deterministic faculty contact lookup for roles/departments.
    faculty_contact = _try_faculty_contact_answer(user_message)
    if faculty_contact:
        return ("direct", faculty_contact, None)

    # Layer 1: Forced PDF routing for policy/reservation keywords
    if _is_forced_pdf(user_message):
        safe_query = user_message.replace('"', "'")
        content = f'{{"tool": "PDF_Knowledge_Base", "query": "{safe_query}"}}'
    else:
        # Layer 3: routing_llm — ONLY classifies which tool to use
        routing_sys = SystemMessage(content=ROUTING_SYSTEM)
        messages_routing = [routing_sys, HumanMessage(content=user_message)]
        print(f"🔀 Routing with {ROUTING_MODEL}...")
        try:
            routing_response = routing_llm.invoke(messages_routing)
            content = routing_response.content.strip()
            print(f"   Router decision: {content[:200]}")
        except Exception as e:
            print(f"⚠️ Routing LLM unavailable ({e}). Falling back to PDF_Knowledge_Base.")
            safe_query = user_message.replace('"', "'")
            content = f'{{"tool": "PDF_Knowledge_Base", "query": "{safe_query}"}}'

    json_match = re.search(
        r'\{\s*"tool"\s*:\s*"([^"]+)"\s*,\s*"query"\s*:\s*"([^"]*?)"\s*\}',
        content, re.DOTALL
    )

    if json_match:
        tool_name = json_match.group(1).strip()
        intent_hint = json_match.group(2).strip()

        if tool_name in ("SQL", "sql"):
            tool_name = "Campus_SQL_Data"
        elif tool_name in ("PDF", "pdf"):
            tool_name = "PDF_Knowledge_Base"

        if tool_name in tools_map:
            if tool_name == "Campus_SQL_Data":
                # Layer 4a: response_llm writes the actual SQL
                query_arg = _generate_sql(user_message, intent_hint)
            else:
                # PDF: use the intent hint as the search query
                query_arg = intent_hint if intent_hint else user_message
            return ("tool", tool_name, query_arg)

    print("⚠️  Router output not parseable — falling back to direct response_llm answer")
    fallback_msg = response_llm.invoke([
        SystemMessage(content=RESPONSE_SYSTEM),
        HumanMessage(content=user_message)
    ])
    return ("direct", fallback_msg.content, None)


# ── Authentication and RBAC (Day 5–7) ─────────────────────────────────────────
REQUIRE_AUTH = os.environ.get("REQUIRE_AUTH", "true").lower() in ("true", "1", "yes")
_rate_limit_buckets = {}


def check_rate_limit(scope: str, limit: int = 10, window_seconds: int = 300, identifier: str = ""):
    """Simple sliding-window rate limiter for auth endpoints (Redis or in-memory fallback)."""
    ip_addr = request.remote_addr or "unknown"
    key = f"campus_chat:ratelimit:{scope}:{ip_addr}:{identifier}"
    now = time.time()

    rc = globals().get("redis_conn")
    if rc:
        try:
            count = rc.incr(key)
            if count == 1:
                rc.expire(key, window_seconds)
            if count > limit:
                return jsonify({
                    "error": "Too Many Requests",
                    "message": "Too many attempts. Please wait a few minutes and try again.",
                }), 429
            return None
        except Exception:
            pass

    bucket = _rate_limit_buckets.get(key, [])
    bucket = [ts for ts in bucket if now - ts < window_seconds]
    if len(bucket) >= limit:
        _rate_limit_buckets[key] = bucket
        return jsonify({
            "error": "Too Many Requests",
            "message": "Too many attempts. Please wait a few minutes and try again.",
        }), 429
    bucket.append(now)
    _rate_limit_buckets[key] = bucket
    return None


def get_or_create_csrf_token() -> str:
    """Return the per-session CSRF token, creating one if needed."""
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return token


def validate_csrf_request():
    """Validate X-CSRF-Token header against session csrf_token for state-changing requests."""
    if os.environ.get("CSRF_ENABLED", "true").lower() not in ("true", "1", "yes"):
        return None
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return None
    # Only enforce CSRF when authenticated via session cookie
    if not session.get("user_id"):
        return None
    expected = session.get("csrf_token")
    provided = request.headers.get("X-CSRF-Token", "").strip()
    if not expected or not provided or not secrets.compare_digest(expected, provided):
        return jsonify({
            "error": "Forbidden",
            "message": "Invalid or missing CSRF token.",
        }), 403
    return None


def get_current_user():
    """Resolve the currently authenticated active user from Flask session or headers."""
    # 1. Check Flask session cookie and verify active status in PostgreSQL
    user_id = session.get("user_id")
    if user_id:
        conn = None
        try:
            conn = get_db_connection()
            cur = conn.cursor()
            cur.execute(
                "SELECT id, username, role, email, full_name, is_active FROM users WHERE id = %s;",
                (user_id,),
            )
            row = cur.fetchone()
            cur.close()
            if not row or not row[5]:
                session.clear()
                return None
            return {
                "id": row[0],
                "username": row[1],
                "role": row[2],
                "email": row[3],
                "full_name": row[4],
                "is_active": bool(row[5]),
            }
        except Exception:
            return {
                "id": user_id,
                "username": session.get("username"),
                "role": session.get("role"),
                "email": session.get("email"),
            }
        finally:
            if conn:
                conn.close()

    # 2. X-Username header for programmatic/API testing
    header_user = request.headers.get("X-Username")
    if header_user:
        conn = None
        try:
            conn = get_db_connection()
            cur = conn.cursor()
            cur.execute(
                "SELECT id, username, role, email, full_name, is_active FROM users WHERE username = %s;",
                (header_user,),
            )
            row = cur.fetchone()
            cur.close()
            if row and row[5]:
                return {
                    "id": row[0],
                    "username": row[1],
                    "role": row[2],
                    "email": row[3],
                    "full_name": row[4],
                    "is_active": bool(row[5]),
                }
        except Exception:
            pass
        finally:
            if conn:
                conn.close()

    # 3. If REQUIRE_AUTH is explicitly disabled, provide demo student fallback
    if not REQUIRE_AUTH:
        return {"id": 0, "username": "guest_student", "role": "student", "email": "guest@vjti.ac.in", "is_active": True}

    return None


def _resolve_session_key(raw_session_id: str) -> str:
    """Isolate chat histories per authenticated user or per-browser guest cookie."""
    clean_sid = (raw_session_id or "default").strip()[:100] or "default"
    user = get_current_user()
    if user and user.get("id"):
        return f"u{user['id']}:{clean_sid}"
    guest_id = session.get("guest_id")
    if not guest_id:
        guest_id = uuid.uuid4().hex[:12]
        session["guest_id"] = guest_id
    return f"g_{guest_id}:{clean_sid}"


def _session_namespace_prefix() -> str:
    """Return the session key prefix owned by the current caller."""
    user = get_current_user()
    if user and user.get("id"):
        return f"u{user['id']}:"
    guest_id = session.get("guest_id")
    if guest_id:
        return f"g_{guest_id}:"
    return "__none__:"


def login_required(f):
    """Decorator requiring a logged-in user."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        user = get_current_user()
        if not user:
            return jsonify({
                "error": "Unauthorized",
                "message": "Authentication required. Please log in first."
            }), 401
        return f(*args, **kwargs)
    return decorated_function


def role_required(*allowed_roles):
    """Decorator requiring specific role(s) (e.g. 'super_admin', 'admin', 'faculty', 'student')."""
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            user = get_current_user()
            if not user:
                return jsonify({
                    "error": "Unauthorized",
                    "message": "Authentication required. Please log in first."
                }), 401
            user_role = user.get("role")
            # Super Admin inherits all Admin permissions
            effective_allowed = set(allowed_roles)
            if "admin" in effective_allowed:
                effective_allowed.add("super_admin")
            if user_role not in effective_allowed:
                return jsonify({
                    "error": "Forbidden",
                    "message": f"Access denied. Requires one of roles: {list(allowed_roles)} (current role: {user_role})"
                }), 403
            return f(*args, **kwargs)
        return decorated_function
    return decorator


# ── Week 4: Wire admin API and register blueprint ─────────────────────────────
# Done here so role_required is already defined above.
init_admin_api(
    doc_mgr=document_manager_w4,
    pipeline=ingestion_pipeline_w4,
    sync_svc=sync_service_w4,
    prefetch_eng=prefetch_engine_w4,
    role_dec=role_required,
)
app.register_blueprint(admin_bp)
print("[Week4] Admin blueprint registered (/api/admin/* and /api/cache/prefetch/*).")

from super_admin_api import super_admin_bp, init_super_admin_api
init_super_admin_api(
    doc_mgr=document_manager_w4,
    sync_svc=sync_service_w4,
    cachemind_inst=cachemind,
    vector_db_inst=vector_db,
)
app.register_blueprint(super_admin_bp)
print("[SuperAdmin] Super Admin blueprint registered (/api/super-admin/* and /api/auth/accept-admin-invitation).")

# ── Authentication Endpoints ──

@app.route("/api/auth/register", methods=["POST"])
def auth_register():
    """Register a new user in PostgreSQL with secure password hashing."""
    data = request.json or {}
    username = data.get("username", "").strip()
    password = data.get("password", "").strip()
    role = data.get("role", "student").strip().lower()
    email = data.get("email", "").strip() or None

    if not username or len(username) < 3:
        return jsonify({"error": "Username must be at least 3 characters"}), 400
    if not password or len(password) < 6:
        return jsonify({"error": "Password must be at least 6 characters"}), 400
    if role not in ("student", "faculty", "admin"):
        return jsonify({"error": "Invalid role. Must be 'student', 'faculty', or 'admin'"}), 400
    if role != "student":
        return jsonify({"error": "Self-registration is only available for student accounts"}), 403

    password_hash = generate_password_hash(password)

    conn = None
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("SELECT id FROM users WHERE username = %s;", (username,))
        if cur.fetchone():
            cur.close()
            return jsonify({"error": "Username already exists"}), 409

        cur.execute(
            "INSERT INTO users (username, password_hash, role, email) VALUES (%s, %s, %s, %s) RETURNING id, username, role, email;",
            (username, password_hash, role, email)
        )
        new_user = cur.fetchone()
        conn.commit()
        cur.close()

        return jsonify({
            "status": "success",
            "message": "User registered successfully",
            "user": {
                "id": new_user[0],
                "username": new_user[1],
                "role": new_user[2],
                "email": new_user[3]
            }
        }), 201
    except Exception as e:
        if conn:
            conn.rollback()
        return jsonify({"error": "Registration failed", "detail": str(e)}), 500
    finally:
        if conn:
            conn.close()


@app.route("/api/auth/login", methods=["POST"])
def auth_login():
    """Authenticate credentials against PostgreSQL and establish a server session."""
    data = request.json or {}
    username = data.get("username", "").strip()
    password = data.get("password", "").strip()

    rate_err = check_rate_limit("login", limit=15, window_seconds=300, identifier=username)
    if rate_err:
        return rate_err

    if not username or not password:
        return jsonify({"error": "Username and password required"}), 400

    conn = None
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("SELECT id, username, password_hash, role, email, full_name, is_active FROM users WHERE username = %s;", (username,))
        row = cur.fetchone()

        if not row:
            cur.close()
            return jsonify({"error": "Invalid username or password"}), 401

        user_id, uname, p_hash, role, email, full_name, is_active = row
        if not check_password_hash(p_hash, password):
            cur.close()
            return jsonify({"error": "Invalid username or password"}), 401

        if not is_active:
            cur.close()
            return jsonify({"error": "Account is deactivated. Contact a Super Admin."}), 403

        cur.execute("UPDATE users SET last_login_at = CURRENT_TIMESTAMP WHERE id = %s;", (user_id,))
        conn.commit()
        cur.close()

        # Establish server-side Flask session
        session["user_id"] = user_id
        session["username"] = uname
        session["role"] = role
        session["email"] = email
        csrf_token = get_or_create_csrf_token()

        return jsonify({
            "status": "success",
            "message": "Logged in successfully",
            "csrf_token": csrf_token,
            "user": {
                "id": user_id,
                "username": uname,
                "role": role,
                "email": email,
                "full_name": full_name,
            }
        }), 200
    except Exception as e:
        return jsonify({"error": "Login error", "detail": str(e)}), 500
    finally:
        if conn:
            conn.close()


@app.route("/api/auth/admin-login", methods=["POST"])
def auth_admin_login():
    """Dedicated administrator login endpoint: accepts admin and super_admin; rejects others with 403."""
    data = request.json or {}
    username = data.get("username", "").strip()
    password = data.get("password", "").strip()

    rate_err = check_rate_limit("admin_login", limit=10, window_seconds=300, identifier=username)
    if rate_err:
        return rate_err

    if not username or not password:
        return jsonify({"error": "Username and password required"}), 400

    conn = None
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute(
            "SELECT id, username, password_hash, role, email, full_name, is_active FROM users WHERE username = %s;",
            (username,),
        )
        row = cur.fetchone()

        if not row or not check_password_hash(row[2], password):
            cur.close()
            return jsonify({"error": "Invalid username or password"}), 401

        user_id, uname, _, role, email, full_name, is_active = row
        if role not in ("admin", "super_admin"):
            cur.close()
            return jsonify({
                "error": "Forbidden",
                "message": "Administrator privileges are required to sign in here.",
            }), 403

        if not is_active:
            cur.close()
            return jsonify({
                "error": "Forbidden",
                "message": "This administrator account has been deactivated.",
            }), 403

        cur.execute("UPDATE users SET last_login_at = CURRENT_TIMESTAMP WHERE id = %s;", (user_id,))
        conn.commit()
        cur.close()

        session["user_id"] = user_id
        session["username"] = uname
        session["role"] = role
        session["email"] = email
        csrf_token = get_or_create_csrf_token()

        return jsonify({
            "status": "success",
            "message": "Admin logged in successfully",
            "csrf_token": csrf_token,
            "user": {
                "id": user_id,
                "username": uname,
                "role": role,
                "email": email,
                "full_name": full_name,
            },
        }), 200
    except Exception as e:
        return jsonify({"error": "Admin login error", "detail": str(e)}), 500
    finally:
        if conn:
            conn.close()


@app.route("/api/auth/logout", methods=["POST"])
def auth_logout():
    """Clear session and log out the user."""
    session.clear()
    return jsonify({"status": "success", "message": "Logged out successfully"}), 200


@app.route("/api/auth/csrf-token", methods=["GET"])
def auth_csrf_token():
    """Return a per-session CSRF token for authenticated state-changing requests."""
    return jsonify({"csrf_token": get_or_create_csrf_token()}), 200


@app.route("/api/auth/me", methods=["GET"])
def auth_me():
    """Return currently authenticated user information."""
    user = get_current_user()
    if user:
        return jsonify({
            "authenticated": True,
            "user": user,
            "csrf_token": get_or_create_csrf_token(),
        }), 200
    return jsonify({"authenticated": False, "user": None}), 200


@app.route("/api/admin/status", methods=["GET"])
@role_required("admin")
def admin_status():
    """Admin-only diagnostic endpoint showing system status."""
    conn = None
    table_counts = {}
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        for tbl in ["faculty", "programs", "cutoffs", "locations", "placements", "users"]:
            cur.execute(f'SELECT COUNT(*) FROM "{tbl}";')
            table_counts[tbl] = cur.fetchone()[0]
        cur.close()
    except Exception as e:
        table_counts["error"] = str(e)
    finally:
        if conn:
            conn.close()

    return jsonify({
        "status": "ok",
        "role": "admin",
        "active_database": "PostgreSQL (campus_chat)",
        "database_connected": True,
        "table_counts": table_counts,
        "redis_connected": sessions.use_redis,
        "redis_active_sessions": len(list(sessions.items())),
        "cachemind": cachemind.get_stats(),
        "evidence_verification": evidence_verifier.get_stats(),
        "message": "Admin privileges verified. All systems operational."
    }), 200


@app.route("/admin", methods=["GET"])
@role_required("admin")
def admin_page():
    """Admin dashboard alias."""
    return admin_status()


# ── CacheMind Endpoints (Week 2) ──────────────────────────────────────────────

@app.route("/api/cache/stats", methods=["GET"])
def cache_stats_endpoint():
    """Return CacheMind performance and hit/miss statistics."""
    stats = cachemind.get_stats()
    return jsonify(stats), 200


@app.route("/api/cache/logs", methods=["GET"])
def cache_logs_endpoint():
    """Return recent CacheMind query lookup logs."""
    limit = request.args.get("limit", default=50, type=int)
    logs = cachemind.get_logs(limit=limit)
    return jsonify({"logs": logs, "count": len(logs)}), 200


@app.route("/api/cache/clear", methods=["POST"])
def cache_clear_endpoint():
    """Flush CacheMind entries and reset statistics."""
    cachemind.clear()
    return jsonify({
        "message": "CacheMind cache and statistics cleared successfully",
        "status": "success"
    }), 200


# ── Week 3 Intelligence Layer Endpoints ──

@app.route("/api/cache/intelligence", methods=["GET"])
def cache_intelligence_endpoint():
    """Return CacheMind Week 3 Intelligence configuration and policy details."""
    stats = cachemind.get_stats()
    return jsonify({
        "status": "ok",
        "eviction_policy": stats.get("eviction_policy"),
        "max_capacity": stats.get("max_capacity"),
        "cached_entries": stats.get("cached_entries_count"),
        "total_evictions": stats.get("total_evictions"),
        "total_ttl_extensions": stats.get("total_ttl_extensions"),
        "total_expired_purges": stats.get("total_expired_purges"),
        "weights": {
            "recency": stats.get("weight_recency"),
            "frequency": stats.get("weight_frequency"),
        },
        "ttl_config": {
            "default_ttl_seconds": stats.get("default_ttl_seconds"),
            "max_ttl_seconds": stats.get("max_ttl_seconds"),
            "extension_factor": cachemind.ttl_extension_factor,
        }
    }), 200


@app.route("/api/cache/purge-expired", methods=["POST"])
def cache_purge_expired_endpoint():
    """Trigger active sweep and eviction of expired entries."""
    purged = cachemind.purge_expired()
    return jsonify({
        "status": "ok",
        "purged_count": purged,
        "active_entries": cachemind.get_stats().get("cached_entries_count")
    }), 200


@app.route("/api/cache/simulate-comparison", methods=["POST"])
def cache_simulate_comparison_endpoint():
    """Run simulated comparison of CacheMind Scored Eviction vs Plain LRU vs Plain LFU."""
    data = request.json or {}
    sample_queries = data.get("queries", [
        "where is the library",
        "hostel fee structure",
        "where is the library",
        "who is the director",
        "where is the library",
        "placement statistics 2024",
        "what is the cutoff for computer engineering",
        "where is the library",
        "who is the hod of electrical",
        "academic calendar overview",
        "where is the library"
    ])
    capacity = int(data.get("capacity", 3))
    results = CacheMind.simulate_policy_comparison(sample_queries, capacity=capacity)
    return jsonify({
        "status": "ok",
        "simulation": results
    }), 200


@app.route("/api/verification/stats", methods=["GET"])
def verification_stats_endpoint():
    """Return Week 5 evidence-verification and hallucination-reduction metrics."""
    return jsonify({
        "status": "ok",
        "verification": evidence_verifier.get_stats(),
    }), 200


@app.route("/api/cache/benchmark", methods=["POST", "GET"])
def cache_benchmark_endpoint():
    """Run Week 8 controlled benchmark (CacheMind vs Plain LRU vs Plain LFU vs Semantic LRU)."""
    from benchmark_week8 import run_controlled_benchmark
    data = (request.get_json(silent=True) or {}) if request.method == "POST" else {}
    capacity = int(data.get("capacity", 6))
    sim_llm_ms = float(data.get("simulated_llm_latency_ms", 1200.0))
    queries = data.get("queries")
    report = run_controlled_benchmark(
        queries=queries,
        capacity=capacity,
        simulated_llm_latency_ms=sim_llm_ms,
        embedding_model=embeddings,
    )
    return jsonify({"status": "ok", "benchmark": report}), 200


# ── Campus Locations & Navigation ───────────────────────────────────────────

def _normalize_lookup_text(value: str) -> str:
    """Normalize campus lookup text for matching."""
    return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()


def _find_campus_location(query: str):
    """Resolve a campus building or department from a user message."""
    normalized = _normalize_lookup_text(query)
    if not normalized:
        return None

    matches = []
    for location in _get_campus_locations():
        aliases = [
            location["name"],
            location["department"] or "",
            *(location.get("aliases") or []),
        ]
        for alias in aliases:
            normalized_alias = _normalize_lookup_text(alias)
            if normalized_alias and re.search(
                rf"(?<![a-z0-9]){re.escape(normalized_alias)}(?![a-z0-9])",
                normalized,
            ):
                matches.append((len(normalized_alias), location))
    return max(matches, key=lambda match: match[0])[1] if matches else None


def _find_campus_location_suggestion(query: str):
    """Resolve a known place name that does not yet have a verified map pin."""
    normalized = _normalize_lookup_text(query)
    if not normalized:
        return None

    matches = []
    verified_locations = _get_campus_locations()
    for location in _get_campus_location_suggestions(verified_locations):
        for alias in [location["name"], *location["aliases"]]:
            normalized_alias = _normalize_lookup_text(alias)
            if normalized_alias and re.search(
                rf"(?<![a-z0-9]){re.escape(normalized_alias)}(?![a-z0-9])",
                normalized,
            ):
                matches.append((len(normalized_alias), location))
    return max(matches, key=lambda match: match[0])[1] if matches else None


def _calculate_campus_route(start_id: str, end_id: str):
    """Return a shortest walking path made only from verified pathway geometry."""
    try:
        current_locations = _get_campus_locations()
    except RuntimeError:
        app.logger.exception("Cannot resolve route endpoints because campus locations are unavailable")
        return None
    CAMPUS_LOCATION_MAP.clear()
    CAMPUS_LOCATION_MAP.update({location["id"]: location for location in current_locations})

    start_node = CAMPUS_LOCATION_ACCESS.get(start_id)
    end_node = CAMPUS_LOCATION_ACCESS.get(end_id)
    if not start_node or not end_node:
        return None

    try:
        path = nx.shortest_path(CAMPUS_GRAPH, source=start_node, target=end_node, weight="distance")
    except (nx.NetworkXNoPath, nx.NodeNotFound):
        return None

    total_distance = 0
    path_coordinates = []
    for idx in range(len(path) - 1):
        current = path[idx]
        nxt = path[idx + 1]
        edge = CAMPUS_GRAPH[current][nxt]
        distance = edge["distance"]
        total_distance += distance
        edge_coordinates = edge["coordinates"]
        if current != edge["from_node"]:
            edge_coordinates = list(reversed(edge_coordinates))
        if path_coordinates and path_coordinates[-1] == edge_coordinates[0]:
            path_coordinates.extend(edge_coordinates[1:])
        else:
            path_coordinates.extend(edge_coordinates)

    if not path_coordinates:
        path_coordinates = [CAMPUS_GRAPH.nodes[path[0]]["coordinates"]]

    return {
        "start": start_id,
        "end": end_id,
        "distance_m": int(total_distance),
        "route": path,
        "path_coordinates": path_coordinates,
        "estimated_walking_minutes": round(total_distance / 84, 1),
        "available": True,
    }


def _campus_location_response(user_message: str):
    """Handle campus map requests before the generic RAG/LLM pipeline."""
    message = user_message.strip()
    if not message:
        return None

    normalized_message = _normalize_lookup_text(message)
    is_location_query = bool(re.search(
        r"\b(where is|where's|show me|find|navigate|directions?|route|how do i reach|take me to)\b",
        message,
        re.IGNORECASE,
    ))
    if not is_location_query:
        return None

    route_match = re.search(r"\bfrom\s+(.+?)\s+to\s+(.+)$", message, re.IGNORECASE)
    route_order = "from_to"
    if not route_match:
        route_match = re.search(r"\bto\s+(.+?)\s+from\s+(.+)$", message, re.IGNORECASE)
        route_order = "to_from"

    start_loc = end_loc = None
    start_suggestion = end_suggestion = None
    if route_match:
        first_query = route_match.group(1).rstrip(" ?.!," )
        second_query = route_match.group(2).rstrip(" ?.!," )
        first = _find_campus_location(first_query)
        second = _find_campus_location(second_query)
        first_suggestion = _find_campus_location_suggestion(first_query)
        second_suggestion = _find_campus_location_suggestion(second_query)
        if route_order == "from_to":
            start_loc, end_loc = first, second
            start_suggestion, end_suggestion = first_suggestion, second_suggestion
        else:
            end_loc, start_loc = first, second
            end_suggestion, start_suggestion = first_suggestion, second_suggestion
    else:
        end_loc = _find_campus_location(message)
        end_suggestion = _find_campus_location_suggestion(message)

    if route_match and (not start_loc or not end_loc):
        if start_suggestion or end_suggestion:
            missing_names = [
                suggestion["name"]
                for suggestion in (start_suggestion, end_suggestion)
                if suggestion
            ]
            return {
                "reply": (
                    f"I recognized {', '.join(missing_names)}, but "
                    f"{'its' if len(missing_names) == 1 else 'their'} map pin "
                    "has not been verified. An administrator must add a verified building entrance "
                    "before I can calculate walking directions."
                ),
                "map_action": {"query": message},
            }
        return {
            "reply": "I couldn't identify both campus locations. Please use known building names, such as Library or Canteen.",
            "map_action": {"query": message},
        }

    if start_loc and end_loc:
        route = _calculate_campus_route(start_loc["id"], end_loc["id"])
        if route:
            return {
                "reply": (
                    f"The mapped walking route from {start_loc['name']} to {end_loc['name']} is "
                    f"{route['distance_m']} metres (about {route['estimated_walking_minutes']} minutes)."
                ),
                "map_action": {"start_id": start_loc["id"], "end_id": end_loc["id"]},
            }
        return {
            "reply": (
                f"I found {start_loc['name']} and {end_loc['name']}, but a verified walking route is unavailable. "
                "The map will not draw a straight-line substitute."
            ),
            "map_action": {"start_id": start_loc["id"], "end_id": end_loc["id"]},
        }

    if end_loc:
        return {
            "reply": (
                f"I found {end_loc['name']}. The campus map is open; please select a starting point "
                "to request directions."
            ),
            "map_action": {"location_id": end_loc["id"]},
        }

    # If the campus navigation graph (with step-by-step reference images) recognizes this query
    # and no verified map pin overrode it above, fall through to navigation.py.
    if detect_navigation_intent(message):
        return None

    if "tpo" in normalized_message or "training and placement office" in normalized_message:
        return {
            "reply": (
                "The Training and Placement Office is a VJTI campus office, but its specific building entrance "
                "or room is not verified in the map data, so I won't guess its physical pin. I opened the map "
                "and searched for TPO."
            ),
            "map_action": {"query": "TPO"},
        }

    if end_suggestion:
        return {
            "reply": (
                f"{end_suggestion['name']} is in the campus place directory, but its map pin has not been verified. "
                "I opened the map search; an administrator must add a verified entrance before it can be shown "
                "or used for directions."
            ),
            "map_action": {"query": end_suggestion["name"]},
        }

    if any(term in normalized_message for term in ("library", "canteen", "gate", "department", "office")):
        return {
            "reply": "I couldn't match that place to a campus location in the available map data.",
            "map_action": {"query": message},
        }

    return None


PLACEMENTS_URL = "https://vjti.ac.in/training-and-placement-office/"


def _placements_response(user_message: str):
    """Return verified placement rows from PostgreSQL, or fall through to local PDF RAG."""
    normalized = _normalize_lookup_text(user_message)
    placement_query = any(term in normalized for term in ("placement", "placements", "tpo"))
    if not placement_query:
        return None

    physical_tpo_location = bool(re.search(r"\b(where is|where's|location of)\b", user_message, re.IGNORECASE)) and (
        "tpo" in normalized or "training and placement office" in normalized
    )
    if physical_tpo_location:
        return None

    try:
        with get_db_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT year, company, branch, package_lpa, students_placed "
                    "FROM placements ORDER BY year DESC NULLS LAST, company LIMIT 20"
                )
                rows = cursor.fetchall()
    except Exception as error:
        print(f"⚠️ Could not query placement records from PostgreSQL: {error}")
        rows = []

    if rows:
        details = [
            f"{year or 'Year not listed'} — {company or 'Company not listed'}; "
            f"{branch or 'Branch not listed'}; package {package if package is not None else 'not listed'} LPA; "
            f"{count if count is not None else 'student count not listed'} students placed"
            for year, company, branch, package, count in rows
        ]
        structured = [
            {
                "year": year,
                "company": company or "On-Campus Overall",
                "branch": branch or "—",
                "package_lpa": float(package) if package is not None else None,
                "students_placed": int(count) if count is not None else None,
            }
            for year, company, branch, package, count in rows
        ]
        return {
            "reply": "Placement records found in the campus database:\n" + "\n".join(details),
            "placements": structured,
        }

    # Table is empty or unavailable: fall through to pdf_search() + local document RAG (Placement Policy.pdf)
    return None


def _try_cutoffs_response(user_message: str):
    """Fast deterministic lookup for VJTI MHT-CET cutoff queries without LLM latency."""
    normalized = _normalize_lookup_text(user_message)
    if not any(term in normalized for term in ("cutoff", "cut off", "cut-off")):
        return None

    years = [int(y) for y in re.findall(r"\b(202[0-9])\b", normalized)]
    branch_map = [
        (("computer", "cse", "cs "), "Computer"),
        (("information technology", " it "), "Information Technology"),
        (("extc", "entc", "telecom", "telecommunication"), "Electronics & Telecom"),
        (("electronics",), "Electronics"),
        (("electrical",), "Electrical"),
        (("mechanical", "mech"), "Mechanical"),
        (("civil",), "Civil"),
        (("production", "prod"), "Production"),
        (("textile",), "Textile"),
    ]
    matched_branch = None
    padded = f" {normalized} "
    for keys, val in branch_map:
        if any(k in padded for k in keys):
            matched_branch = val
            break

    cat_map = [
        (("gopens", "open", "general"), "GOPENS"),
        (("lopens", "ladies open"), "LOPENS"),
        (("gobcs", "obc"), "GOBCS"),
        (("gscs", " sc "), "GSCS"),
        (("gsts", " st "), "GSTS"),
        (("ews",), "EWS"),
    ]
    matched_cat = None
    for keys, val in cat_map:
        if any(k in padded for k in keys):
            matched_cat = val
            break

    clauses = []
    params = []
    if years:
        clauses.append("year = ANY(%s)")
        params.append(years)
    if matched_branch:
        clauses.append("branch ILIKE %s")
        params.append(f"%{matched_branch}%")
    if matched_cat:
        clauses.append("category ILIKE %s")
        params.append(f"%{matched_cat}%")

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = (
        f"SELECT year, branch, category, percentile "
        f"FROM cutoffs {where_sql} "
        f"ORDER BY year DESC, percentile DESC, branch ASC LIMIT 40"
    )
    try:
        with get_db_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(sql, tuple(params))
                rows = cursor.fetchall()
    except Exception as error:
        print(f"⚠️ Fast cutoff lookup failed: {error}")
        return None

    if not rows:
        return None

    lines = [
        f"- **{yr}** | {br} | `{cat}`: **{pct:.2f}%ile**"
        for yr, br, cat, pct in rows
    ]
    return {
        "reply": f"Here are the VJTI cutoff percentiles ({len(rows)} record(s)):\n" + "\n".join(lines)
    }


def _try_programs_response(user_message: str):
    """Fast deterministic lookup for VJTI program intake/duration queries without LLM latency."""
    normalized = _normalize_lookup_text(user_message)
    if not any(term in normalized for term in ("intake", "seats", "seat matrix", "programs", "courses", "branches offered")):
        return None

    padded = f" {normalized} "
    level_filter = None
    if any(k in padded for k in (" b tech ", " b.tech ", " btech ", " undergraduate ", " ug ")):
        level_filter = "Undergraduate"
    elif any(k in padded for k in (" m tech ", " m.tech ", " mtech ", " postgraduate ", " pg ", " mca ")):
        level_filter = "Postgraduate"
    elif " diploma " in padded:
        level_filter = "Diploma"

    dept_map = [
        (("computer", "cse", "cs "), "Computer"),
        (("information technology", " it "), "Information Technology"),
        (("extc", "entc", "telecom"), "Telecom"),
        (("electronics",), "Electronics"),
        (("electrical",), "Electrical"),
        (("mechanical", "mech"), "Mechanical"),
        (("civil",), "Civil"),
        (("production", "prod"), "Production"),
        (("textile",), "Textile"),
        (("structural",), "Structural"),
        (("mca",), "MCA"),
    ]
    matched_dept = None
    for keys, val in dept_map:
        if any(k in padded for k in keys):
            matched_dept = val
            break

    clauses = []
    params = []
    if level_filter:
        clauses.append("level = %s")
        params.append(level_filter)
    if matched_dept:
        clauses.append("(program_name ILIKE %s OR department ILIKE %s)")
        params.extend([f"%{matched_dept}%", f"%{matched_dept}%"])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = (
        f"SELECT program_name, level, intake, duration_years "
        f"FROM programs {where_sql} "
        f"ORDER BY level ASC, program_name ASC LIMIT 60"
    )
    try:
        with get_db_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(sql, tuple(params))
                rows = cursor.fetchall()
    except Exception as error:
        print(f"⚠️ Fast program lookup failed: {error}")
        return None

    if not rows:
        return None

    lines = [
        f"- **{name}** ({lvl}) — Intake: **{intake}** seats, Duration: {dur} years"
        for name, lvl, intake, dur in rows
    ]
    return {
        "reply": f"Here are the VJTI programs and sanctioned intakes ({len(rows)} record(s)):\n" + "\n".join(lines)
    }


@app.route("/api/faculty", methods=["GET"])
def faculty_directory_endpoint():
    """Public in-app faculty directory backed by PostgreSQL."""
    dept = request.args.get("department", "").strip()
    search = request.args.get("q", "").strip()

    clauses = []
    params = []
    if dept:
        patterns = _dept_patterns_for_query(f" {dept.lower()} ") or [dept]
        sub = []
        for pat in patterns:
            sub.append("department ILIKE %s")
            params.append(f"%{pat}%")
        clauses.append("(" + " OR ".join(sub) + ")")
    if search:
        term = f"%{search}%"
        clauses.append("(name ILIKE %s OR department ILIKE %s OR designation ILIKE %s OR aliases ILIKE %s)")
        params.extend([term, term, term, term])

    where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    sql = (
        "SELECT name, department, designation, email "
        f"FROM faculty{where_sql} ORDER BY department, name LIMIT 100;"
    )

    try:
        with get_db_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(sql, params)
                rows = cursor.fetchall()
        faculty_list = [
            {
                "name": r[0],
                "department": r[1],
                "designation": r[2],
                "email": r[3],
            }
            for r in rows
        ]
        return jsonify({"faculty": faculty_list, "count": len(faculty_list)}), 200
    except Exception as error:
        app.logger.exception("Failed to load faculty directory from PostgreSQL")
        return jsonify({"error": "Could not load faculty directory.", "detail": str(error)}), 503


@app.route("/api/placements", methods=["GET"])
def placements_directory_endpoint():
    """Public in-app placements endpoint using PostgreSQL records or local Placement Policy.pdf."""
    try:
        with get_db_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT year, company, branch, package_lpa, students_placed "
                    "FROM placements ORDER BY year DESC NULLS LAST, company LIMIT 50"
                )
                rows = cursor.fetchall()
    except Exception:
        rows = []

    if rows:
        records = [
            {
                "year": r[0],
                "company": r[1],
                "branch": r[2],
                "package_lpa": r[3],
                "students_placed": r[4],
            }
            for r in rows
        ]
        return jsonify({"source": "postgresql", "records": records, "count": len(records)}), 200

    rag_text = pdf_search("placement policy eligibility criteria TPO")
    return jsonify({
        "source": "pdf_rag" if rag_text else "unavailable",
        "records": [],
        "policy_excerpt": rag_text or "Local placement information is currently unavailable.",
    }), 200


@app.route("/api/campus/locations", methods=["GET", "POST"])
def campus_locations_endpoint():
    """List verified campus map pins publicly or save one as an administrator."""
    if request.method == "GET":
        try:
            locations = _get_campus_locations()
        except RuntimeError as error:
            return jsonify({"error": str(error)}), 503
        CAMPUS_LOCATION_MAP.clear()
        CAMPUS_LOCATION_MAP.update({location["id"]: location for location in locations})
        return jsonify({
            "locations": locations,
            "count": len(locations),
            "suggestions": _get_campus_location_suggestions(locations),
            "boundary": CAMPUS_BOUNDARY,
            "boundary_source": CAMPUS_BOUNDARY_SOURCE,
        })

    user = get_current_user()
    if not user:
        return jsonify({"error": "Unauthorized", "message": "Authentication required. Please log in first."}), 401
    if user.get("role") != "admin":
        return jsonify({"error": "Only administrators can save verified campus locations."}), 403

    data = request.get_json(silent=True) or {}
    name = str(data.get("name", "")).strip()
    description = str(data.get("description", "")).strip()
    source = str(data.get("source", "")).strip()
    department = str(data.get("department", "")).strip() or None
    aliases = data.get("aliases", [])
    verified = data.get("verified") is True
    try:
        latitude = float(data.get("latitude"))
        longitude = float(data.get("longitude"))
    except (TypeError, ValueError):
        return jsonify({"error": "Select a valid point on the campus map."}), 400

    if not name or not source or not verified:
        return jsonify({
            "error": "A name, verification source, and explicit verification confirmation are required."
        }), 400
    if len(name) > 200 or len(description) > 1000 or len(source) > 500:
        return jsonify({"error": "Location fields exceed the permitted length."}), 400
    if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        return jsonify({"error": "Coordinates are outside valid latitude/longitude ranges."}), 400
    if not isinstance(aliases, list) or any(not isinstance(alias, str) for alias in aliases):
        return jsonify({"error": "Aliases must be a list of text values."}), 400
    clean_aliases = [alias.strip()[:100] for alias in aliases if alias.strip()]

    try:
        with get_db_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS campus_map_locations (
                        id BIGSERIAL PRIMARY KEY,
                        name TEXT NOT NULL,
                        department TEXT,
                        description TEXT,
                        aliases TEXT[] NOT NULL DEFAULT '{}',
                        latitude DOUBLE PRECISION NOT NULL,
                        longitude DOUBLE PRECISION NOT NULL,
                        source TEXT NOT NULL,
                        verified_by TEXT NOT NULL,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )
                """)
                cursor.execute("""
                    INSERT INTO campus_map_locations
                        (name, department, description, aliases, latitude, longitude, source, verified_by)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING id
                """, (
                    name, department, description or None, clean_aliases,
                    latitude, longitude, source, user["username"],
                ))
                location_id = cursor.fetchone()[0]
    except psycopg2.Error as error:
        app.logger.exception("Could not save verified campus location")
        return jsonify({"error": "The campus location could not be saved to PostgreSQL."}), 503

    location = {
        "id": f"location_{location_id}",
        "name": name,
        "department": department,
        "description": description,
        "aliases": clean_aliases,
        "latitude": latitude,
        "longitude": longitude,
        "source": source,
        "verified": True,
        "floor": None,
        "room": None,
    }
    CAMPUS_LOCATION_MAP[location["id"]] = location
    return jsonify({"location": location}), 201


@app.route("/api/campus/locations/search", methods=["GET"])
def campus_location_search_endpoint():
    """Search campus locations by building name, department, room, or alias."""
    query = request.args.get("q", "").strip()
    if not query:
        return jsonify({"locations": []}), 400

    matches = []
    normalized = _normalize_lookup_text(query)
    try:
        locations = _get_campus_locations()
    except RuntimeError as error:
        return jsonify({"error": str(error)}), 503
    for location in locations:
        haystack = " ".join([
            location["name"],
            location.get("department") or "",
            location.get("description") or "",
            *(location.get("aliases") or []),
            location.get("room") or "",
        ]).lower()
        if normalized in haystack:
            matches.append(location)
    return jsonify({"locations": matches, "count": len(matches)})


@app.route("/api/campus/locations/<location_id>", methods=["GET"])
def campus_location_detail_endpoint(location_id):
    """Return a single campus location record."""
    location = CAMPUS_LOCATION_MAP.get(location_id)
    if not location:
        return jsonify({"error": "Location not found", "message": f"No campus location matches '{location_id}'."}), 404
    return jsonify({"location": location})


@app.route("/api/campus/route", methods=["GET"])
def campus_route_endpoint():
    """Return the shortest valid walking route between two campus locations."""
    start_id = request.args.get("start", "").strip()
    end_id = request.args.get("end", "").strip()

    if not start_id or not end_id:
        return jsonify({"error": "Both start and end are required", "message": "Use ?start=<id>&end=<id> to request a route."}), 400

    start_location = CAMPUS_LOCATION_MAP.get(start_id)
    end_location = CAMPUS_LOCATION_MAP.get(end_id)
    if not start_location or not end_location:
        return jsonify({"error": "Unknown route request", "message": "One or both campus locations were not found."}), 404

    route = _calculate_campus_route(start_id, end_id)
    if not route:
        return jsonify({
            "error": "Route unavailable",
            "message": "A verified walking route is not available for this campus pair yet.",
            "start": start_id,
            "end": end_id,
        }), 404

    return jsonify(route)


@app.route("/api/chat", methods=["POST"])
def chat_endpoint():
    """Standard JSON response endpoint (non-streaming, open to guests and logged-in users)."""
    data         = request.json or {}
    user_message = data.get("message", "").strip()
    raw_sid      = data.get("session_id", "default")
    session_id   = _resolve_session_key(raw_sid)

    if not user_message:
        return jsonify({"error": "Empty message"}), 400

    if session_id not in sessions:
        sessions[session_id] = []

    chat_history = sessions[session_id]

    # Week 4: record query transition and trigger predictive prefetching before early returns
    prefetch_engine_w4.record_user_query(session_id, user_message)
    _user_ctx = get_current_user()
    prefetch_engine_w4.trigger_prefetch_if_applicable(
        current_query=user_message,
        session_id=session_id,
        auth_role=_user_ctx.get("role", "student") if _user_ctx else "student",
        user_id=_user_ctx.get("id") if _user_ctx else None,
    )

    direct_response = _placements_response(user_message)
    if direct_response is None:
        direct_response = _campus_location_response(user_message)
    if direct_response is not None:
        chat_history.append(HumanMessage(content=user_message))
        chat_history.append(AIMessage(content=direct_response["reply"]))
        _trim_history(session_id, chat_history)
        cachemind.store(user_message, direct_response)
        direct_response["cached"] = False
        return jsonify(direct_response)

    # ── CacheMind Semantic Cache Intercept (Week 2) ──
    is_hit, cached_response, similarity, cache_lat_ms, matched_q = cachemind.lookup(user_message)
    if is_hit and cached_response:
        print(f"[CacheMind] HIT: '{user_message}' matched '{matched_q}' (sim={similarity:.4f}, {cache_lat_ms:.2f}ms)")
        cached_reply = cached_response.get("reply", "")
        chat_history.append(HumanMessage(content=user_message))
        chat_history.append(AIMessage(content=cached_reply))
        _trim_history(session_id, chat_history)
        # Week 4: notify prefetch engine for hit-accuracy telemetry
        prefetch_engine_w4.notify_cache_hit(user_message, cached_response, latency_ms=cache_lat_ms)

        resp = dict(cached_response)
        resp["cached"] = True
        resp["cache_similarity"] = round(similarity, 4)
        resp["cache_latency_ms"] = round(cache_lat_ms, 2)
        resp["matched_query"] = matched_q
        return jsonify(resp)

    # ── Cache MISS: Proceed with normal pipeline ──
    faculty_directory, faculty_rows = _try_faculty_directory_rows(user_message)
    if faculty_directory:
        chat_history.append(HumanMessage(content=user_message))
        chat_history.append(AIMessage(content=faculty_directory))
        _trim_history(session_id, chat_history)
        resp_data = {"reply": faculty_directory}
        if faculty_rows:
            resp_data["faculty"] = faculty_rows
        cachemind.store(user_message, resp_data)
        resp_data["cached"] = False
        return jsonify(resp_data)

    fast_sql_resp = _try_cutoffs_response(user_message) or _try_programs_response(user_message)
    if fast_sql_resp is not None:
        chat_history.append(HumanMessage(content=user_message))
        chat_history.append(AIMessage(content=fast_sql_resp["reply"]))
        _trim_history(session_id, chat_history)
        cachemind.store(user_message, fast_sql_resp)
        fast_sql_resp["cached"] = False
        return jsonify(fast_sql_resp)

    response_sys = SystemMessage(content=RESPONSE_SYSTEM)
    chat_history.append(HumanMessage(content=user_message))

    route_type, arg1, arg2 = _run_routing(user_message, chat_history)

    # ── serve_pdf ──
    if route_type == "serve_pdf":
        pdf_filename, friendly_msg = arg1, arg2
        print(f"📄 Serving PDF directly: {pdf_filename}")
        chat_history.append(AIMessage(content=friendly_msg))
        _trim_history(session_id, chat_history)
        resp_data = {
            "reply":          friendly_msg,
            "serve_pdf":      pdf_filename,
            "serve_pdf_path": os.path.join(DOCS_FOLDER, pdf_filename),
        }
        cachemind.store(user_message, resp_data)
        resp_data["cached"] = False
        return jsonify(resp_data)

    # ── hardcoded ──
    if route_type == "hardcoded":
        answer, source_file = arg1, arg2
        print(f"📋 Hardcoded fact returned")
        chat_history.append(AIMessage(content=answer))
        _trim_history(session_id, chat_history)
        resp_data = {"reply": answer, "source_file": source_file}
        cachemind.store(user_message, resp_data)
        resp_data["cached"] = False
        return jsonify(resp_data)
    
        # ── navigation ──
    if route_type == "navigation":
        nav_result = arg1
        nav_text = nav_result.get("summary", "")
        chat_history.append(AIMessage(content=nav_text))
        _trim_history(session_id, chat_history)
        resp_data = {
            "reply": nav_text,
            "navigation": nav_result.get("directions"),
        }
        cachemind.store(user_message, resp_data)
        resp_data["cached"] = False
        return jsonify(resp_data)

    # ── direct (no tool call) ──
    if route_type == "direct":
        chat_history.append(AIMessage(content=arg1))
        _trim_history(session_id, chat_history)
        resp_data = {"reply": arg1}
        cachemind.store(user_message, resp_data)
        resp_data["cached"] = False
        return jsonify(resp_data)

    # ── tool call → response_llm ──
    tool_name, query_arg = arg1, arg2
    print(f"⚙️  Executing {tool_name}...")
    if tool_name in ["Campus_SQL_Data", "SQL"]:
        result, query_arg = _run_sql_with_repair(user_message, query_arg)
    else:
        result = tools_map[tool_name](query_arg)
    final_task_note = _build_final_task_note(tool_name, user_message)

    print(f"   📊 Tool result (first 300 chars): {str(result)[:300]}")

    try:
        if tool_name in ["Campus_SQL_Data", "SQL"]:
            chat_history.append(AIMessage(content=f'{{"tool":"{tool_name}","sql":"{query_arg}"}}'))
            chat_history.append(HumanMessage(
                content=(
                    f"SQL RESULT:\n{result}\n\n"
                    f"FINAL TASK: Use only this SQL result to answer the user's question: '{user_message}'. "
                    f"{final_task_note}"
                )
            ))
            print(f"✍️  Generating answer with {RESPONSE_MODEL}...")
            final_response = response_llm.invoke([response_sys] + chat_history[-6:])
        else:
            isolated_prompt = HumanMessage(
                content=(
                    f"RETRIEVED DOCUMENT CONTENT:\n{result}\n\n"
                    f"---\n"
                    f"USER QUESTION: {user_message}\n\n"
                    f"INSTRUCTION: {final_task_note}\n"
                    f"Find the exact sentence or bullet in the RETRIEVED DOCUMENT CONTENT "
                    f"that answers the question. Copy the number/fact VERBATIM. "
                    f"Do not use any other knowledge."
                )
            )
            print(f"✍️  Generating answer with {RESPONSE_MODEL}...")
            final_response = response_llm.invoke([response_sys, isolated_prompt])
            chat_history.append(AIMessage(content=f'{{"tool":"{tool_name}","query":"{query_arg}"}}'))
            chat_history.append(HumanMessage(
                content=f"TOOL OUTPUT:\n{result}\n\nFINAL TASK: answer '{user_message}'. {final_task_note}"
            ))
        bot_text = _sanitize_response_style(final_response.content)
    except Exception as e:
        print(f"⚠️ Response LLM unavailable ({e}). Synthesizing answer from retrieved context.")
        if tool_name in ["Campus_SQL_Data", "SQL"]:
            bot_text = f"Here is the database information: {str(result)[:300]}"
        else:
            clean_res = str(result).replace("[OFFICIAL SOURCE: ", "Source: ").strip()
            bot_text = f"Information retrieved from campus documents:\n{clean_res[:400]}"
        final_response = AIMessage(content=bot_text)

    bot_text, verification_meta = _verify_tool_answer(user_message, bot_text, tool_name, str(result))
    if verification_meta["status"] != "verified":
        print(
            f"🛡️  [Week5 EvidenceVerifier] {verification_meta['status'].upper()} "
            f"(score={verification_meta['support_score']}): {verification_meta['unsupported_claims']}"
        )

    chat_history.append(AIMessage(content=bot_text))
    _trim_history(session_id, chat_history)

    source_file = _extract_pdf_source(bot_text, str(result))

    response_data = {
        "reply": bot_text,
        "verification": verification_meta,
    }
    if source_file:
        response_data["source_file"] = source_file
        response_data["source_path"] = os.path.join(DOCS_FOLDER, source_file)

    # Store cache entry only when answer was not rejected as unverified
    if verification_meta["status"] != "rejected":
        cachemind.store(user_message, response_data)
    response_data["cached"] = False
    return jsonify(response_data)


@app.route("/api/chat/stream", methods=["POST"])
def chat_stream_endpoint():
    """
    Option B — Streaming SSE endpoint (open to guests and logged-in users).
    Sends tokens to the frontend as they are generated so the user sees
    text appearing immediately instead of waiting for the full response.

    Response format: Server-Sent Events (SSE)
      data: {"token": "Hello"}
      data: {"token": " there"}
      data: {"done": true, "source_file": "...", "serve_pdf": "..."}

    Frontend usage (fetch with ReadableStream):
      const resp = await fetch('/api/chat/stream', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ message, session_id })
      })
      const reader = resp.body.getReader()
      const decoder = new TextDecoder()
      while (true) {
        const { done, value } = await reader.read()
        if (done) break
        const lines = decoder.decode(value).split('\\n')
        for (const line of lines) {
          if (line.startsWith('data: ')) {
            const payload = JSON.parse(line.slice(6))
            if (payload.token) appendTokenToUI(payload.token)
            if (payload.done)  handleDone(payload)
          }
        }
      }
    """
    data         = request.json or {}
    user_message = data.get("message", "").strip()
    raw_sid      = data.get("session_id", "default")
    session_id   = _resolve_session_key(raw_sid)

    if not user_message:
        return jsonify({"error": "Empty message"}), 400

    if session_id not in sessions:
        sessions[session_id] = []

    chat_history = sessions[session_id]

    # Week 4: record query transition and trigger predictive prefetching before early returns
    prefetch_engine_w4.record_user_query(session_id, user_message)
    _user_ctx_stream = get_current_user()
    prefetch_engine_w4.trigger_prefetch_if_applicable(
        current_query=user_message,
        session_id=session_id,
        auth_role=_user_ctx_stream.get("role", "student") if _user_ctx_stream else "student",
        user_id=_user_ctx_stream.get("id") if _user_ctx_stream else None,
    )

    direct_response = _placements_response(user_message)
    if direct_response is None:
        direct_response = _campus_location_response(user_message)
    if direct_response is not None:
        reply_text = direct_response["reply"]
        chat_history.append(HumanMessage(content=user_message))
        chat_history.append(AIMessage(content=reply_text))
        _trim_history(session_id, chat_history)
        cachemind.store(user_message, direct_response)

        def generate_direct():
            for word in reply_text.split(" "):
                yield f"data: {json.dumps({'token': word + ' '})}\n\n"
            done_payload = dict(direct_response)
            done_payload["done"] = True
            done_payload["cached"] = False
            done_payload["final_reply"] = reply_text
            yield f"data: {json.dumps(done_payload)}\n\n"

        return Response(
            stream_with_context(generate_direct()),
            mimetype="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
                "Access-Control-Allow-Origin": "*",
            },
        )

    # ── CacheMind Semantic Cache Intercept (Week 2) ──
    is_hit, cached_response, similarity, cache_lat_ms, matched_q = cachemind.lookup(user_message)
    if is_hit and cached_response:
        print(f"🎯 CacheMind HIT (Stream): '{user_message}' matched '{matched_q}' (sim={similarity:.4f}, {cache_lat_ms:.2f}ms)")
        cached_reply = cached_response.get("reply", "")
        chat_history.append(HumanMessage(content=user_message))
        chat_history.append(AIMessage(content=cached_reply))
        _trim_history(session_id, chat_history)

        # Week 4: notify prefetch engine for hit-accuracy telemetry
        prefetch_engine_w4.notify_cache_hit(user_message, cached_response, latency_ms=cache_lat_ms)

        def generate_cached():
            for word in cached_reply.split(" "):
                yield f"data: {json.dumps({'token': word + ' '})}\n\n"
            done_payload = dict(cached_response)
            done_payload["done"] = True
            done_payload["cached"] = True
            done_payload["cache_similarity"] = round(similarity, 4)
            done_payload["cache_latency_ms"] = round(cache_lat_ms, 2)
            done_payload["matched_query"] = matched_q
            done_payload["final_reply"] = cached_reply
            yield f"data: {json.dumps(done_payload)}\n\n"

        return Response(
            stream_with_context(generate_cached()),
            mimetype="text/event-stream",
            headers={
                "Cache-Control":               "no-cache",
                "X-Accel-Buffering":           "no",
                "Access-Control-Allow-Origin": "*",
            },
        )

    # ── Cache MISS: Proceed with normal streaming pipeline ──
    response_sys = SystemMessage(content=RESPONSE_SYSTEM)
    chat_history.append(HumanMessage(content=user_message))

    def generate():
        faculty_directory, faculty_rows = _try_faculty_directory_rows(user_message)
        if faculty_directory:
            chat_history.append(AIMessage(content=faculty_directory))
            _trim_history(session_id, chat_history)
            for word in faculty_directory.split(" "):
                yield f"data: {json.dumps({'token': word + ' '})}\n\n"
            store_fac = {"reply": faculty_directory}
            done_fac = {"done": True, "cached": False, "final_reply": faculty_directory}
            if faculty_rows:
                store_fac["faculty"] = faculty_rows
                done_fac["faculty"] = faculty_rows
            cachemind.store(user_message, store_fac)
            yield f"data: {json.dumps(done_fac)}\n\n"
            return

        fast_sql_resp = _try_cutoffs_response(user_message) or _try_programs_response(user_message)
        if fast_sql_resp is not None:
            reply_fast = fast_sql_resp["reply"]
            chat_history.append(AIMessage(content=reply_fast))
            _trim_history(session_id, chat_history)
            for word in reply_fast.split(" "):
                yield f"data: {json.dumps({'token': word + ' '})}\n\n"
            cachemind.store(user_message, fast_sql_resp)
            yield f"data: {json.dumps({'done': True, 'cached': False, 'final_reply': reply_fast})}\n\n"
            return

        route_type, arg1, arg2 = _run_routing(user_message, chat_history)

        # ── navigation ──
        if route_type == "navigation":
            nav_result = arg1
            nav_text = nav_result.get("summary", "")
            chat_history.append(AIMessage(content=nav_text))
            _trim_history(session_id, chat_history)
            for word in nav_text.split(" "):
                yield f"data: {json.dumps({'token': word + ' '})}\n\n"
            cachemind.store(user_message, {"reply": nav_text, "navigation": nav_result.get("directions")})
            yield f"data: {json.dumps({'done': True, 'cached': False, 'navigation': nav_result.get('directions'), 'final_reply': nav_text})}\n\n"
            return
        
        # ── serve_pdf ──
        if route_type == "serve_pdf":
            pdf_filename, friendly_msg = arg1, arg2
            print(f"📄 Serving PDF directly: {pdf_filename}")
            chat_history.append(AIMessage(content=friendly_msg))
            _trim_history(session_id, chat_history)
            for word in friendly_msg.split(" "):
                yield f"data: {json.dumps({'token': word + ' '})}\n\n"
            cachemind.store(user_message, {
                "reply": friendly_msg,
                "serve_pdf": pdf_filename,
                "serve_pdf_path": os.path.join(DOCS_FOLDER, pdf_filename)
            })
            yield f"data: {json.dumps({'done': True, 'cached': False, 'serve_pdf': pdf_filename, 'serve_pdf_path': os.path.join(DOCS_FOLDER, pdf_filename), 'final_reply': friendly_msg})}\n\n"
            return

        # ── hardcoded ──
        if route_type == "hardcoded":
            answer, source_file = arg1, arg2
            print(f"📋 Hardcoded fact returned")
            chat_history.append(AIMessage(content=answer))
            _trim_history(session_id, chat_history)
            for word in answer.split(" "):
                yield f"data: {json.dumps({'token': word + ' '})}\n\n"
            cachemind.store(user_message, {"reply": answer, "source_file": source_file})
            yield f"data: {json.dumps({'done': True, 'cached': False, 'source_file': source_file, 'final_reply': answer})}\n\n"
            return

        # ── direct ──
        if route_type == "direct":
            chat_history.append(AIMessage(content=arg1))
            _trim_history(session_id, chat_history)
            for word in arg1.split(" "):
                yield f"data: {json.dumps({'token': word + ' '})}\n\n"
            cachemind.store(user_message, {"reply": arg1})
            yield f"data: {json.dumps({'done': True, 'cached': False, 'final_reply': arg1})}\n\n"
            return

        # ── tool call → stream response_llm ──
        tool_name, query_arg = arg1, arg2
        print(f"⚙️  Executing {tool_name}...")
        if tool_name in ["Campus_SQL_Data", "SQL"]:
            result, query_arg = _run_sql_with_repair(user_message, query_arg)
        else:
            result = tools_map[tool_name](query_arg)
        final_task_note = _build_final_task_note(tool_name, user_message)

        print(f"   📊 Tool result (first 300 chars): {str(result)[:300]}")

        if tool_name in ["Campus_SQL_Data", "SQL"]:
            chat_history.append(AIMessage(content=f'{{"tool":"{tool_name}","sql":"{query_arg}"}}'))
            chat_history.append(HumanMessage(
                content=(
                    f"SQL RESULT:\n{result}\n\n"
                    f"FINAL TASK: Use only this SQL result to answer the user's question: '{user_message}'. "
                    f"{final_task_note}"
                )
            ))
            stream_messages = [response_sys] + chat_history[-6:]
        else:
            isolated_prompt = HumanMessage(
                content=(
                    f"RETRIEVED DOCUMENT CONTENT:\n{result}\n\n"
                    f"---\n"
                    f"USER QUESTION: {user_message}\n\n"
                    f"INSTRUCTION: {final_task_note}\n"
                    f"Find the exact sentence or bullet in the RETRIEVED DOCUMENT CONTENT "
                    f"that answers the question. Copy the number/fact VERBATIM. "
                    f"Do not use any other knowledge."
                )
            )
            stream_messages = [response_sys, isolated_prompt]
            chat_history.append(AIMessage(content=f'{{"tool":"{tool_name}","query":"{query_arg}"}}'))
            chat_history.append(HumanMessage(
                content=f"TOOL OUTPUT:\n{result}\n\nFINAL TASK: answer '{user_message}'. {final_task_note}"
            ))

        print(f"✍️  Streaming answer with {RESPONSE_MODEL}...")
        full_response = ""
        try:
            for chunk in response_llm.stream(stream_messages):
                token = chunk.content
                if token:
                    full_response += token
        except Exception as e:
            print(f"❌ Streaming error: {e}")
            if not full_response:
                clean_res = str(result).replace("[OFFICIAL SOURCE: ", "Source: ").strip()
                full_response = f"Information retrieved from campus documents:\n{clean_res[:400]}"
            yield f"data: {json.dumps({'token': full_response})}\n\n"

        cleaned_response = _sanitize_response_style(full_response)
        cleaned_response, verification_meta = _verify_tool_answer(
            user_message, cleaned_response, tool_name, str(result)
        )
        for word in cleaned_response.split(" "):
            yield f"data: {json.dumps({'token': word + ' '})}\n\n"
        chat_history.append(AIMessage(content=cleaned_response))
        _trim_history(session_id, chat_history)

        source_file = _extract_pdf_source(cleaned_response, str(result))

        store_payload = {"reply": cleaned_response, "verification": verification_meta}
        done_payload = {
            "done": True,
            "cached": False,
            "final_reply": cleaned_response,
            "verification": verification_meta,
        }
        if source_file:
            store_payload["source_file"] = source_file
            store_payload["source_path"] = os.path.join(DOCS_FOLDER, source_file)
            done_payload["source_file"] = source_file
            done_payload["source_path"] = os.path.join(DOCS_FOLDER, source_file)

        if verification_meta["status"] != "rejected":
            cachemind.store(user_message, store_payload)

        yield f"data: {json.dumps(done_payload)}\n\n"

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control":               "no-cache",
            "X-Accel-Buffering":           "no",
            "Access-Control-Allow-Origin": "*",
        },
    )


@app.route("/api/history", methods=["GET"])
def history_endpoint():
    raw_sid = request.args.get("session_id", "default")
    session_id = _resolve_session_key(raw_sid)
    if session_id not in sessions:
        return jsonify({"session_id": raw_sid, "history": []})
    serialized = []
    for msg in sessions[session_id]:
        if isinstance(msg, HumanMessage):
            serialized.append({"role": "user",      "content": msg.content})
        elif isinstance(msg, AIMessage):
            serialized.append({"role": "assistant", "content": msg.content})
    return jsonify({"session_id": raw_sid, "history": serialized})


@app.route("/api/reset", methods=["POST"])
def reset_endpoint():
    data       = request.json or {}
    raw_sid    = data.get("session_id", "default")
    session_id = _resolve_session_key(raw_sid)
    if session_id in sessions:
        sessions.pop(session_id)
    return jsonify({"status": "ok", "message": f"Session '{raw_sid}' cleared."})


@app.route("/api/sessions", methods=["GET"])
def sessions_endpoint():
    prefix = _session_namespace_prefix()
    return jsonify({
        "sessions": [
            {"session_id": sid[len(prefix):], "message_count": len(msgs)}
            for sid, msgs in sessions.items()
            if sid.startswith(prefix)
        ]
    })


@app.route("/api/health", methods=["GET"])
def health():
    return jsonify({
        "status":         "ok",
        "routing_model":  ROUTING_MODEL,
        "response_model": RESPONSE_MODEL,
    })


@app.route("/debug/docs", methods=["GET"])
def debug_docs():
    import glob
    files = glob.glob(os.path.join(DOCS_FOLDER, "*.pdf"))
    return {
        "docs_folder": DOCS_FOLDER,
        "exists":      os.path.isdir(DOCS_FOLDER),
        "pdf_files":   sorted([os.path.basename(f) for f in files]),
    }


@app.route("/docs/<path:filename>", methods=["GET"])
def serve_document(filename):
    """Serve PDFs from campus_documents."""
    return send_from_directory(DOCS_FOLDER, filename)

@app.route("/nav-images/<path:filename>", methods=["GET"])
def serve_navigation_image(filename):
    """Serve navigation reference images to the frontend."""
    return send_from_directory(NAV_IMAGES_FOLDER, filename)

# ── Entry point ───────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import atexit

    # Week 4: Start background website sync scheduler
    sync_interval_hours = int(os.getenv("SYNC_INTERVAL_HOURS", "6"))
    sync_enabled = os.getenv("SYNC_ENABLED", "true").lower() in ("true", "1", "yes")
    if sync_enabled and sync_service_w4:
        try:
            sync_service_w4.start_scheduler(interval_hours=sync_interval_hours)
            atexit.register(sync_service_w4.stop_scheduler)
            print(f"🔄 VJTI Website Sync Scheduler started (interval={sync_interval_hours}h)")
        except Exception as e:
            print(f"⚠️  Could not start VJTI Website Sync Scheduler: {e}")

    print("\n" + "=" * 60)
    print(f"🤖 VJTI Bot API starting...")
    print(f"   Routing model  : {ROUTING_MODEL}  (Call #1 — picks tool only)")
    print(f"   Response model : {RESPONSE_MODEL}  (Call #2 — writes SQL + answers)")
    print(f"   Docs folder    : {DOCS_FOLDER}")
    print(f"   Navigation images folder : {NAV_IMAGES_FOLDER}")
    print(f"   Endpoints      : /api/chat         (JSON)")
    print(f"                    /api/chat/stream  (SSE streaming)")
    print(f"                    /api/admin/*      (Week 4 Admin Management)")
    print(f"   Week 4 Features: Prefetch Engine, Document Ingestion, Website Sync")
    print("=" * 60)

    # Use use_reloader=False to prevent duplicate background schedulers in dev mode
    is_debug = os.getenv("FLASK_DEBUG", "false").lower() in ("true", "1")
    app.run(host="0.0.0.0", port=5000, debug=is_debug, use_reloader=False)