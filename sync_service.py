"""
sync_service.py — Automatic VJTI Website Synchronization Service (Week 4)

Monitors approved VJTI college website pages (academic notices, circulars, admissions, calendars)
for newly published or updated PDF documents:
- Respects strict security: Only allowlisted HTTPS domain (vjti.ac.in), SSRF prevention,
  rate limits, size limits, and timeout protection.
- Resolves relative URLs safely.
- Detects new and modified documents using SHA-256 hashes against PostgreSQL document_versions.
- Downloads new/modified PDFs and dispatches them through DocumentIngestionPipeline.
- Records synchronization status in document_sync_sources and document_sync_history.
- Scheduler using APScheduler (configurable via SYNC_INTERVAL_HOURS, default 6 hours).
- Can run embedded in Flask or standalone via: python sync_service.py
"""

import os
import sys
import time
import socket
import urllib.parse
from datetime import datetime
from typing import Dict, Any, List, Optional, Set, Tuple
import requests
from bs4 import BeautifulSoup
from apscheduler.schedulers.background import BackgroundScheduler


ALLOWED_DOMAINS = ["vjti.ac.in", "www.vjti.ac.in"]
MAX_DOWNLOAD_SIZE_BYTES = int(os.environ.get("MAX_PDF_SIZE_MB", 25)) * 1024 * 1024
DEFAULT_SYNC_HOURS = int(os.environ.get("SYNC_INTERVAL_HOURS", 6))
REQUEST_TIMEOUT_SEC = 10
RATE_LIMIT_DELAY_SEC = 1.0

VJTI_FACULTY_PAGES: List[Tuple[str, str]] = [
    ("Computer & IT", "https://vjti.ac.in/computer-it/"),
    ("Electrical Engineering", "https://vjti.ac.in/electrical-engineering/"),
    ("Electronics Engineering", "https://vjti.ac.in/electronics-engineering/"),
    ("Civil & Environmental Engineering", "https://vjti.ac.in/civil-environmental-engineering/"),
    ("Mechanical Engineering", "https://vjti.ac.in/mechanical-engineering/"),
    ("Production Engineering", "https://vjti.ac.in/production-engineering/"),
    ("Structural Engineering", "https://vjti.ac.in/structural-engineering/"),
    ("Textile Engineering", "https://vjti.ac.in/textile-engineering/"),
]


def is_safe_url(url: str) -> bool:
    """
    Validate that the URL belongs strictly to approved VJTI HTTPS domains
    and does NOT target internal or private network IP addresses (SSRF defense).
    """
    try:
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme.lower() != "https":
            return False

        hostname = (parsed.hostname or "").lower()
        if not any(hostname == domain or hostname.endswith("." + domain) for domain in ALLOWED_DOMAINS):
            return False

        # Resolve IP to verify it's not a private or loopback address
        ip_addr = socket.gethostbyname(hostname)
        octets = [int(o) for o in ip_addr.split(".")]
        # 127.x.x.x, 10.x.x.x, 192.168.x.x, 172.16-31.x.x, 169.254.x.x
        if octets[0] == 127 or octets[0] == 10:
            return False
        if octets[0] == 192 and octets[1] == 168:
            return False
        if octets[0] == 172 and (16 <= octets[1] <= 31):
            return False
        if octets[0] == 169 and octets[1] == 254:
            return False
        return True
    except Exception:
        return False


class VJTIWebsiteSyncService:
    """
    Automated discovery and ingestion of public VJTI college PDFs.
    """

    def __init__(self, db_connection_factory=None, ingestion_pipeline=None, cachemind_instance=None):
        self.get_db_conn = db_connection_factory
        self.ingestion_pipeline = ingestion_pipeline
        self.cachemind = cachemind_instance
        self.scheduler = BackgroundScheduler(daemon=True)
        self.is_running = False
        self._sync_in_progress = False

    def start_scheduler(self, interval_hours: Optional[int] = None):
        """Start the background scheduler."""
        hours = interval_hours or DEFAULT_SYNC_HOURS
        if not self.is_running:
            self.scheduler.add_job(
                self.sync_all_sources,
                "interval",
                hours=hours,
                id="vjti_website_sync_job",
                replace_existing=True,
            )
            self.scheduler.start()
            self.is_running = True
            print(f"🌐 VJTI Website Synchronization Scheduler started (interval={hours}h).")

    def stop_scheduler(self):
        """Stop background scheduler."""
        if self.is_running:
            self.scheduler.shutdown(wait=False)
            self.is_running = False
            print("🌐 VJTI Website Synchronization Scheduler stopped.")

    def get_status(self) -> Dict[str, Any]:
        """Return synchronization service health and job status."""
        last_history = self._get_latest_history()
        next_run = None
        if self.is_running:
            try:
                job = self.scheduler.get_job("vjti_website_sync_job")
                if job and job.next_run_time:
                    next_run = job.next_run_time.isoformat()
            except Exception:
                pass
        return {
            "scheduler_running": self.is_running,
            "sync_in_progress": self._sync_in_progress,
            "interval_hours": DEFAULT_SYNC_HOURS,
            "next_scheduled_sync": next_run,
            "allowed_domains": ALLOWED_DOMAINS,
            "last_sync": last_history,
        }

    def _get_latest_history(self) -> Optional[Dict[str, Any]]:
        """Fetch the most recent sync history record."""
        if not self.get_db_conn:
            return None
        try:
            conn = self.get_db_conn()
            cur = conn.cursor()
            cur.execute("""
                SELECT id, source_url, docs_found, docs_downloaded, docs_updated, status, started_at, completed_at
                FROM document_sync_history 
                ORDER BY started_at DESC LIMIT 1;
            """)
            r = cur.fetchone()
            cur.close()
            conn.close()
            if r:
                return {
                    "id": r[0],
                    "source_url": r[1],
                    "docs_found": r[2],
                    "docs_downloaded": r[3],
                    "docs_updated": r[4],
                    "status": r[5],
                    "started_at": r[6].isoformat() if r[6] else None,
                    "completed_at": r[7].isoformat() if r[7] else None,
                }
        except Exception:
            pass
        return None

    def get_sources(self) -> List[Dict[str, Any]]:
        """List configured sync sources from database."""
        if not self.get_db_conn:
            return []
        try:
            conn = self.get_db_conn()
            cur = conn.cursor()
            cur.execute("""
                SELECT id, name, category, source_url, is_enabled, check_interval_minutes, last_checked_at, last_status, error_count
                FROM document_sync_sources
                ORDER BY id ASC;
            """)
            rows = cur.fetchall()
            cur.close()
            conn.close()
            return [{
                "id": r[0],
                "name": r[1],
                "category": r[2],
                "source_url": r[3],
                "is_enabled": r[4],
                "check_interval_minutes": r[5],
                "last_checked_at": r[6].isoformat() if r[6] else None,
                "last_status": r[7],
                "error_count": r[8],
            } for r in rows]
        except Exception as e:
            print(f"⚠️ Error loading sync sources: {e}")
            return []

    def get_history(self, limit: int = 20) -> List[Dict[str, Any]]:
        """Return historical sync cycles."""
        if not self.get_db_conn:
            return []
        try:
            conn = self.get_db_conn()
            cur = conn.cursor()
            cur.execute("""
                SELECT h.id, h.source_id, s.name, h.source_url, h.docs_found, 
                       h.docs_downloaded, h.docs_updated, h.status, h.error_message, h.started_at, h.completed_at
                FROM document_sync_history h
                LEFT JOIN document_sync_sources s ON s.id = h.source_id
                ORDER BY h.started_at DESC LIMIT %s;
            """, (limit,))
            rows = cur.fetchall()
            cur.close()
            conn.close()
            return [{
                "id": r[0],
                "source_id": r[1],
                "source_name": r[2] or "All Sources",
                "source_url": r[3],
                "docs_found": r[4],
                "docs_downloaded": r[5],
                "docs_updated": r[6],
                "status": r[7],
                "error_message": r[8],
                "started_at": r[9].isoformat() if r[9] else None,
                "completed_at": r[10].isoformat() if r[10] else None,
            } for r in rows]
        except Exception as e:
            print(f"⚠️ Error fetching sync history: {e}")
            return []

    def sync_all_sources(self) -> Dict[str, Any]:
        """Execute a full synchronization cycle across all enabled sources."""
        if self._sync_in_progress:
            return {"status": "in_progress", "message": "A sync cycle is already actively executing"}

        self._sync_in_progress = True
        total_found = 0
        total_downloaded = 0
        total_updated = 0
        results = []

        sources = [s for s in self.get_sources() if s["is_enabled"]]
        print(f"🌐 Starting VJTI sync cycle across {len(sources)} active sources...")

        try:
            for src in sources:
                res = self.sync_source(src["id"], src["source_url"], src["name"])
                results.append(res)
                total_found += res.get("docs_found", 0)
                total_downloaded += res.get("docs_downloaded", 0)
                total_updated += res.get("docs_updated", 0)
                time.sleep(RATE_LIMIT_DELAY_SEC)

            # Sync all structured PostgreSQL tables (faculty, programs, placements, cutoffs)
            tables_res = self.sync_structured_tables()

            # Record overall history
            self._record_history(
                source_id=None,
                source_url="All Enabled Sources",
                docs_found=total_found,
                docs_downloaded=total_downloaded,
                docs_updated=total_updated,
                status="completed",
            )
            return {
                "status": "success",
                "sources_checked": len(sources),
                "total_found": total_found,
                "total_downloaded": total_downloaded,
                "total_updated": total_updated,
                "faculty_sync": tables_res.get("faculty"),
                "tables_sync": tables_res,
                "details": results,
            }
        except Exception as e:
            self._record_history(
                source_id=None,
                source_url="All Enabled Sources",
                docs_found=total_found,
                docs_downloaded=total_downloaded,
                docs_updated=total_updated,
                status="failed",
                error_message=str(e),
            )
            return {"status": "error", "error": str(e)}
        finally:
            self._sync_in_progress = False

    def sync_source(self, source_id: int, source_url: str, source_name: str) -> Dict[str, Any]:
        """
        Check a single approved VJTI URL, discover PDF links, download new/modified files,
        and ingest them.
        """
        print(f"🔍 Syncing source [{source_id}]: {source_name} ({source_url})")

        if not is_safe_url(source_url):
            self._update_source_status(source_id, status="invalid_url", error=True)
            return {"source_id": source_id, "status": "rejected_unsafe_url", "docs_found": 0}

        headers = {
            "User-Agent": "VJTI-CampusChat-SyncBot/1.0 (Official Academic Portal Ingestion; +https://vjti.ac.in)",
        }

        docs_found = 0
        docs_downloaded = 0
        docs_updated = 0
        error_msg = None

        try:
            resp = requests.get(source_url, headers=headers, timeout=REQUEST_TIMEOUT_SEC)
            if resp.status_code != 200:
                raise RuntimeError(f"HTTP {resp.status_code} from source page")

            soup = BeautifulSoup(resp.text, "html.parser")
            pdf_links = self._extract_pdf_links(soup, source_url)
            docs_found = len(pdf_links)
            print(f"   Found {docs_found} PDF link(s) on page.")

            # Process discovered PDF links
            from document_ingestion import DIR_INCOMING
            os.makedirs(DIR_INCOMING, exist_ok=True)

            for pdf_url, link_text in pdf_links:
                if not is_safe_url(pdf_url):
                    continue

                time.sleep(0.5)  # Politeness delay
                download_res = self._download_and_ingest_pdf(
                    pdf_url=pdf_url,
                    link_text=link_text,
                    source_url=source_url,
                    category=source_name,
                )
                if download_res.get("action") == "downloaded":
                    docs_downloaded += 1
                elif download_res.get("action") == "updated":
                    docs_updated += 1

            self._update_source_status(source_id, status="success", error=False)
            status_str = "completed"

        except Exception as e:
            error_msg = str(e)
            status_str = "failed"
            self._update_source_status(source_id, status="error", error=True)
            print(f"⚠️ Error syncing source {source_id}: {e}")

        # Record source history
        self._record_history(
            source_id=source_id,
            source_url=source_url,
            docs_found=docs_found,
            docs_downloaded=docs_downloaded,
            docs_updated=docs_updated,
            status=status_str,
            error_message=error_msg,
        )

        return {
            "source_id": source_id,
            "source_name": source_name,
            "docs_found": docs_found,
            "docs_downloaded": docs_downloaded,
            "docs_updated": docs_updated,
            "status": status_str,
            "error": error_msg,
        }

    def _extract_pdf_links(self, soup: BeautifulSoup, base_url: str) -> List[Tuple[str, str]]:
        """Extract and resolve all .pdf hrefs safely."""
        links: List[Tuple[str, str]] = []
        seen = set()

        for a in soup.find_all("a", href=True):
            raw_href = a["href"].strip()
            if not raw_href or raw_href.startswith("#") or raw_href.startswith("javascript:"):
                continue

            resolved_url = urllib.parse.urljoin(base_url, raw_href)
            # Normalize and strip queries/fragments for link matching
            parsed = urllib.parse.urlparse(resolved_url)
            if parsed.path.lower().endswith(".pdf"):
                clean_url = urllib.parse.urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", "", ""))
                if clean_url not in seen and is_safe_url(clean_url):
                    seen.add(clean_url)
                    link_title = a.get_text().strip() or os.path.basename(parsed.path)
                    links.append((clean_url, link_title))

        return links

    def _download_and_ingest_pdf(
        self,
        pdf_url: str,
        link_text: str,
        source_url: str,
        category: str,
    ) -> Dict[str, Any]:
        """Download remote PDF into staging, check content hash, and ingest."""
        from document_ingestion import DIR_INCOMING
        headers = {"User-Agent": "VJTI-CampusChat-SyncBot/1.0"}

        try:
            # HEAD request to check content length
            head_resp = requests.head(pdf_url, headers=headers, timeout=REQUEST_TIMEOUT_SEC, allow_redirects=True)
            content_len = int(head_resp.headers.get("Content-Length", 0))
            if content_len > MAX_DOWNLOAD_SIZE_BYTES:
                print(f"⚠️ Skipping {pdf_url}: size ({content_len} bytes) exceeds limit")
                return {"action": "skipped_size"}

            # GET request
            get_resp = requests.get(pdf_url, headers=headers, timeout=REQUEST_TIMEOUT_SEC * 2, stream=True)
            if get_resp.status_code != 200:
                return {"action": "failed_download"}

            # Save to temporary incoming staging file
            fname = os.path.basename(urllib.parse.urlparse(pdf_url).path) or f"sync_doc_{int(time.time())}.pdf"
            if not fname.lower().endswith(".pdf"):
                fname += ".pdf"
            staging_path = os.path.join(DIR_INCOMING, f"sync_{int(time.time())}_{fname}")

            with open(staging_path, "wb") as f:
                for chunk in get_resp.iter_content(chunk_size=65536):
                    f.write(chunk)

            # Check if this document exists by source URL in PostgreSQL
            existing_doc_id = self._find_doc_id_by_source_url(pdf_url)

            # Ingest through automated pipeline
            if self.ingestion_pipeline:
                res = self.ingestion_pipeline.process_file(
                    filepath=staging_path,
                    title=link_text if len(link_text) > 4 else None,
                    source_url=pdf_url,
                    upload_source="sync",
                    uploaded_by="vjti_sync_bot",
                    visibility="public",
                    auto_approve=False,  # Enforce administrative review
                    replace_doc_id=existing_doc_id,
                )
                action = "updated" if existing_doc_id else ("downloaded" if res.get("status") == "success" else "skipped")
                return {"action": action, "result": res}

            return {"action": "downloaded_only", "path": staging_path}

        except Exception as e:
            print(f"⚠️ Error downloading {pdf_url}: {e}")
            return {"action": "error", "error": str(e)}

    def _find_doc_id_by_source_url(self, source_url: str) -> Optional[int]:
        """Check if a document from this exact URL has already been recorded."""
        if not self.get_db_conn:
            return None
        try:
            conn = self.get_db_conn()
            cur = conn.cursor()
            cur.execute("SELECT id FROM documents WHERE source_url = %s LIMIT 1;", (source_url,))
            r = cur.fetchone()
            cur.close()
            conn.close()
            return r[0] if r else None
        except Exception:
            return None

    def _update_source_status(self, source_id: int, status: str, error: bool = False):
        """Update last_checked_at and status in document_sync_sources."""
        if not self.get_db_conn:
            return
        try:
            conn = self.get_db_conn()
            cur = conn.cursor()
            cur.execute("""
                UPDATE document_sync_sources 
                SET last_checked_at = CURRENT_TIMESTAMP,
                    last_status = %s,
                    error_count = CASE WHEN %s THEN error_count + 1 ELSE error_count END
                WHERE id = %s;
            """, (status, error, source_id))
            conn.commit()
            cur.close()
            conn.close()
        except Exception:
            pass

    def _record_history(
        self,
        source_id: Optional[int],
        source_url: str,
        docs_found: int,
        docs_downloaded: int,
        docs_updated: int,
        status: str,
        error_message: Optional[str] = None,
    ):
        """Insert a sync history row."""
        if not self.get_db_conn:
            return
        try:
            conn = self.get_db_conn()
            cur = conn.cursor()
            cur.execute("""
                INSERT INTO document_sync_history 
                    (source_id, source_url, docs_found, docs_downloaded, docs_updated, status, error_message, completed_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP);
            """, (source_id, source_url, docs_found, docs_downloaded, docs_updated, status, error_message))
            conn.commit()
            cur.close()
            conn.close()
        except Exception as e:
            print(f"⚠️ Error recording sync history: {e}")

    def sync_faculty_directory(self) -> Dict[str, Any]:
        """
        Scrape official VJTI department pages (strictly allowlisted HTTPS URLs)
        and upsert faculty records into PostgreSQL `faculty`.
        """
        import re

        if not self.get_db_conn:
            return {"status": "skipped", "reason": "No DB connection factory"}

        headers = {
            "User-Agent": "VJTI-CampusChat-SyncBot/1.0 (+https://vjti.ac.in)",
        }
        email_re = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]*vjti\.ac\.in", re.IGNORECASE)
        discovered: List[Tuple[str, str, str, str]] = []
        pages_checked = 0
        errors: List[str] = []

        for dept_name, url in VJTI_FACULTY_PAGES:
            if not is_safe_url(url):
                continue
            try:
                resp = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT_SEC)
                if resp.status_code != 200:
                    errors.append(f"{dept_name}: HTTP {resp.status_code}")
                    continue
                pages_checked += 1
                soup = BeautifulSoup(resp.text, "html.parser")
                for tr in soup.find_all("tr"):
                    cells = [td.get_text(" ", strip=True) for td in tr.find_all(["td", "th"])]
                    if len(cells) < 4:
                        continue
                    row_email = None
                    email_idx = -1
                    for idx, cell in enumerate(cells):
                        m = email_re.search(cell)
                        if m:
                            row_email = m.group(0).lower()
                            email_idx = idx
                            break
                    if not row_email or email_idx < 2:
                        continue
                    # Typical layout: [SrNo, Name, Designation, Email, ...] or [Name, Designation, Email, ...]
                    if cells[0].rstrip(".").isdigit() and email_idx >= 3:
                        raw_name = cells[1].strip()
                        raw_desig = cells[2].strip()
                    else:
                        raw_name = cells[email_idx - 2].strip()
                        raw_desig = cells[email_idx - 1].strip()

                    if not raw_name or len(raw_name) < 3 or raw_name.lower() in {"name", "sr. no.", "sr no"}:
                        continue
                    discovered.append((raw_name[:200], dept_name, (raw_desig or "Faculty")[:200], row_email))
                time.sleep(0.4)
            except Exception as exc:
                errors.append(f"{dept_name}: {exc}")

        if not discovered:
            return {
                "status": "no_records",
                "pages_checked": pages_checked,
                "inserted": 0,
                "updated": 0,
                "errors": errors,
            }

        inserted = 0
        updated = 0
        conn = self.get_db_conn()
        cur = conn.cursor()
        try:
            for name, dept, desig, email in discovered:
                cur.execute("SELECT id, name, department, designation FROM faculty WHERE LOWER(email) = LOWER(%s) LIMIT 1;", (email,))
                existing = cur.fetchone()
                if existing:
                    if existing[1] != name or existing[2] != dept or existing[3] != desig:
                        cur.execute(
                            "UPDATE faculty SET name = %s, department = %s, designation = %s WHERE id = %s;",
                            (name, dept, desig, existing[0]),
                        )
                        updated += 1
                else:
                    cur.execute(
                        "INSERT INTO faculty (name, department, designation, email, aliases) VALUES (%s, %s, %s, %s, %s);",
                        (name, dept, desig, email, name.lower()),
                    )
                    inserted += 1
            conn.commit()
        except Exception as exc:
            conn.rollback()
            errors.append(f"DB error: {exc}")
        finally:
            cur.close()
            conn.close()

        return {
            "status": "success",
            "pages_checked": pages_checked,
            "discovered": len(discovered),
            "inserted": inserted,
            "updated": updated,
            "errors": errors,
        }

    def sync_programs_directory(self) -> Dict[str, Any]:
        """
        Scrape official VJTI UG, PG, and Diploma admission pages and upsert
        program intake records into PostgreSQL `programs`.
        """
        import re

        if not self.get_db_conn:
            return {"status": "skipped", "reason": "No DB connection factory"}

        pages = [
            ("Undergraduate", 4, "B.Tech ", "https://vjti.ac.in/undergraduate-admission/"),
            ("Postgraduate", 2, "M.Tech ", "https://vjti.ac.in/post-graduate-admission/"),
            ("Diploma", 3, "Diploma in ", "https://vjti.ac.in/diploma-admission/"),
        ]
        headers = {"User-Agent": "VJTI-CampusChat-SyncBot/1.0 (+https://vjti.ac.in)"}
        discovered: List[Tuple[str, str, str, int, int]] = []
        pages_checked = 0
        errors: List[str] = []

        for level, duration, prefix, url in pages:
            if not is_safe_url(url):
                continue
            try:
                resp = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT_SEC)
                if resp.status_code != 200:
                    errors.append(f"{level}: HTTP {resp.status_code}")
                    continue
                pages_checked += 1
                soup = BeautifulSoup(resp.text, "html.parser")
                for table in soup.find_all("table"):
                    rows = table.find_all("tr")
                    if not rows:
                        continue
                    header_cells = [c.get_text(" ", strip=True).lower() for c in rows[0].find_all(["th", "td"])]
                    if not any("name of the program" in h for h in header_cells):
                        continue
                    if not any("intake" in h for h in header_cells):
                        continue
                    name_idx = next(i for i, h in enumerate(header_cells) if "name of the program" in h)
                    intake_idx = next(i for i, h in enumerate(header_cells) if "sanctioned intake" in h and "ciwgc" not in h and "fn" not in h)

                    for tr in rows[1:]:
                        cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
                        if len(cells) <= max(name_idx, intake_idx):
                            continue
                        raw_name = re.sub(r"\s+", " ", cells[name_idx]).strip()
                        intake_m = re.search(r"\d+", cells[intake_idx])
                        if not raw_name or not intake_m:
                            continue
                        intake = int(intake_m.group(0))
                        # Preserve M.C.A / MCA without prefixing M.Tech
                        if level == "Postgraduate" and "mca" in raw_name.lower():
                            prog_name = raw_name
                            dept = "Computer"
                        else:
                            prog_name = raw_name if raw_name.lower().startswith(("b.tech", "m.tech", "diploma")) else f"{prefix}{raw_name}"
                            dept = raw_name.split("(")[0].strip()
                        discovered.append((prog_name[:200], level, dept[:120], intake, duration))
                time.sleep(0.3)
            except Exception as exc:
                errors.append(f"{level}: {exc}")

        if not discovered:
            return {"status": "no_records", "pages_checked": pages_checked, "inserted": 0, "updated": 0, "errors": errors}

        inserted = 0
        updated = 0
        conn = self.get_db_conn()
        cur = conn.cursor()
        try:
            for prog_name, level, dept, intake, duration in discovered:
                cur.execute(
                    "SELECT id, intake, department, duration_years FROM programs WHERE LOWER(program_name) = LOWER(%s) AND LOWER(level) = LOWER(%s) LIMIT 1;",
                    (prog_name, level),
                )
                existing = cur.fetchone()
                if existing:
                    if existing[1] != intake or existing[2] != dept or existing[3] != duration:
                        cur.execute(
                            "UPDATE programs SET intake = %s, department = %s, duration_years = %s WHERE id = %s;",
                            (intake, dept, duration, existing[0]),
                        )
                        updated += 1
                else:
                    cur.execute(
                        "INSERT INTO programs (program_name, level, department, intake, duration_years) VALUES (%s, %s, %s, %s, %s);",
                        (prog_name, level, dept, intake, duration),
                    )
                    inserted += 1
            conn.commit()
        except Exception as exc:
            conn.rollback()
            errors.append(f"DB error: {exc}")
        finally:
            cur.close()
            conn.close()

        return {
            "status": "success",
            "pages_checked": pages_checked,
            "discovered": len(discovered),
            "inserted": inserted,
            "updated": updated,
            "errors": errors,
        }

    def sync_placements_directory(self) -> Dict[str, Any]:
        """
        Scrape official VJTI Training & Placement Office page for the latest B.Tech
        placement PDF reports and upsert branch-wise summary rows into `placements`.
        """
        import io
        import re
        from pypdf import PdfReader

        if not self.get_db_conn:
            return {"status": "skipped", "reason": "No DB connection factory"}

        tpo_url = "https://vjti.ac.in/training-and-placement-office/"
        if not is_safe_url(tpo_url):
            return {"status": "rejected_unsafe_url", "inserted": 0, "updated": 0}

        headers = {"User-Agent": "VJTI-CampusChat-SyncBot/1.0 (+https://vjti.ac.in)"}
        errors: List[str] = []
        discovered: List[Tuple[int, str, str, float, int]] = []
        pdfs_checked = 0

        try:
            resp = requests.get(tpo_url, headers=headers, timeout=REQUEST_TIMEOUT_SEC)
            if resp.status_code != 200:
                return {"status": "error", "error": f"HTTP {resp.status_code}", "inserted": 0, "updated": 0}

            soup = BeautifulSoup(resp.text, "html.parser")
            pdf_targets: List[Tuple[int, str]] = []
            for table in soup.find_all("table"):
                rows = table.find_all("tr")
                if not rows:
                    continue
                hdr = [c.get_text(" ", strip=True).lower() for c in rows[0].find_all(["th", "td"])]
                if hdr[:2] != ["year", "view"]:
                    continue
                for tr in rows[1:]:
                    cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
                    links = [a.get("href") for a in tr.find_all("a", href=True) if ".pdf" in a.get("href", "").lower()]
                    if not cells or not links:
                        continue
                    yr_matches = re.findall(r"20\d{2}", cells[0])
                    if not yr_matches:
                        continue
                    # e.g. "2026 - 2027" -> 2027, "2025 - 2026" -> 2026
                    end_year = int(yr_matches[-1]) if len(yr_matches[-1]) == 4 else (2000 + int(yr_matches[-1]))
                    pdf_url = urllib.parse.urljoin(tpo_url, links[0])
                    if "btech" in pdf_url.lower() or "b.tech" in pdf_url.lower() or "ug-placement" in pdf_url.lower():
                        pdf_targets.append((end_year, pdf_url))
                if pdf_targets:
                    break

            for year_val, pdf_url in pdf_targets[:2]:
                if not is_safe_url(pdf_url):
                    continue
                try:
                    pdf_resp = requests.get(pdf_url, headers=headers, timeout=15)
                    if pdf_resp.status_code != 200:
                        errors.append(f"{year_val}: HTTP {pdf_resp.status_code}")
                        continue
                    pdfs_checked += 1
                    reader = PdfReader(io.BytesIO(pdf_resp.content))
                    page_text = reader.pages[0].extract_text() or ""
                    for raw_line in page_text.splitlines():
                        line = re.sub(r"\s+", " ", raw_line).strip()
                        # Format A (2026-27): "1 B.Tech Computer 75 56 74.67 70 LPA"
                        m_a = re.match(
                            r"^\d+\s+B\.?\s*Tech\s+([A-Za-z &]+?)\s+(\d+)\s+(\d+)\s+(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)\s*LPA",
                            line,
                            re.IGNORECASE,
                        )
                        if m_a:
                            branch = f"B.Tech {m_a.group(1).strip()}"
                            placed = int(m_a.group(3))
                            highest_lpa = float(m_a.group(5))
                            discovered.append((year_val, "On-Campus Overall", branch, highest_lpa, placed))
                            continue
                        # Format B (2025-26): "1 B. Tech Computer 87 74 + 3 = 77 88.51 50 19.74"
                        m_b = re.match(
                            r"^\d+\s+B\.?\s*Tech\s+([A-Za-z &]+?)\s+\d+\s+\d+\s*\+\s*\d+\s*=\s*(\d+)\s+\d+(?:\.\d+)?\s+(\d+(?:\.\d+)?)\s+\d+(?:\.\d+)?",
                            line,
                            re.IGNORECASE,
                        )
                        if m_b:
                            branch = f"B.Tech {m_b.group(1).strip()}"
                            placed = int(m_b.group(2))
                            highest_lpa = float(m_b.group(3))
                            discovered.append((year_val, "On-Campus Overall", branch, highest_lpa, placed))
                except Exception as exc:
                    errors.append(f"{year_val}: {exc}")
        except Exception as exc:
            errors.append(f"TPO fetch error: {exc}")

        if not discovered:
            return {"status": "no_records", "pdfs_checked": pdfs_checked, "inserted": 0, "updated": 0, "errors": errors}

        inserted = 0
        updated = 0
        conn = self.get_db_conn()
        cur = conn.cursor()
        try:
            for year_val, company, branch, pkg_lpa, placed in discovered:
                cur.execute(
                    "SELECT id, package_lpa, students_placed FROM placements WHERE year = %s AND LOWER(company) = LOWER(%s) AND LOWER(branch) = LOWER(%s) LIMIT 1;",
                    (year_val, company, branch),
                )
                existing = cur.fetchone()
                if existing:
                    if abs(float(existing[1] or 0) - pkg_lpa) > 0.01 or int(existing[2] or 0) != placed:
                        cur.execute(
                            "UPDATE placements SET package_lpa = %s, students_placed = %s WHERE id = %s;",
                            (pkg_lpa, placed, existing[0]),
                        )
                        updated += 1
                else:
                    cur.execute(
                        "INSERT INTO placements (year, company, branch, package_lpa, students_placed) VALUES (%s, %s, %s, %s, %s);",
                        (year_val, company, branch, pkg_lpa, placed),
                    )
                    inserted += 1
            conn.commit()
        except Exception as exc:
            conn.rollback()
            errors.append(f"DB error: {exc}")
        finally:
            cur.close()
            conn.close()

        return {
            "status": "success",
            "pdfs_checked": pdfs_checked,
            "discovered": len(discovered),
            "inserted": inserted,
            "updated": updated,
            "errors": errors,
        }

    def sync_cutoffs_directory(self) -> Dict[str, Any]:
        """
        Scrape official VJTI UG admission page for the latest B.Tech cutoff PDF
        and upsert category percentiles into PostgreSQL `cutoffs`.
        """
        import io
        import re
        from pypdf import PdfReader

        if not self.get_db_conn:
            return {"status": "skipped", "reason": "No DB connection factory"}

        ug_url = "https://vjti.ac.in/undergraduate-admission/"
        if not is_safe_url(ug_url):
            return {"status": "rejected_unsafe_url", "inserted": 0, "updated": 0}

        headers = {"User-Agent": "VJTI-CampusChat-SyncBot/1.0 (+https://vjti.ac.in)"}
        errors: List[str] = []
        discovered: List[Tuple[int, str, str, float]] = []

        try:
            resp = requests.get(ug_url, headers=headers, timeout=REQUEST_TIMEOUT_SEC)
            if resp.status_code != 200:
                return {"status": "error", "error": f"HTTP {resp.status_code}", "inserted": 0, "updated": 0}

            soup = BeautifulSoup(resp.text, "html.parser")
            cutoff_pdf = None
            cutoff_year = 2025
            for a in soup.find_all("a", href=True):
                href = a.get("href", "")
                txt = a.get_text(" ", strip=True).lower()
                if ".pdf" in href.lower() and ("cut off" in txt or "cut-off" in href.lower()) and "direct second" not in txt and "dse" not in href.lower():
                    cutoff_pdf = urllib.parse.urljoin(ug_url, href)
                    yr_m = re.search(r"(20\d{2})", txt + " " + href)
                    if yr_m:
                        cutoff_year = int(yr_m.group(1))
                    break

            if not cutoff_pdf or not is_safe_url(cutoff_pdf):
                return {"status": "no_records", "inserted": 0, "updated": 0, "errors": ["No UG cutoff PDF found"]}

            pdf_resp = requests.get(cutoff_pdf, headers=headers, timeout=15)
            if pdf_resp.status_code != 200:
                return {"status": "error", "error": f"PDF HTTP {pdf_resp.status_code}", "inserted": 0, "updated": 0}

            reader = PdfReader(io.BytesIO(pdf_resp.content))
            page_text = reader.pages[0].extract_text() or ""
            # Columns on page 1: GOPEN GSEBC GSC GST GVJ GNT1 GNT2 GNT3 GOBC EWS
            cat_map = [
                (0, "GOPENS"),
                (2, "GSCS"),
                (3, "GSTS"),
                (8, "GOBCS"),
                (9, "EWS"),
            ]
            branch_normalize = {
                "COMPUTER ENGINEERING": "Computer Engineering",
                "INFORMATION TECHNOLOGY": "Information Technology",
                "ELECTRONICS AND TELICOMUNICATION": "Electronics & Telecom",
                "ELECTRONICS AND TELECOMMUNICATION": "Electronics & Telecom",
                "ELECTRONICS ENGINEERING": "Electronics Engineering",
                "ELECTRICAL ENGINEERING": "Electrical Engineering",
                "MECHANICAL ENGINEERING": "Mechanical Engineering",
                "CIVIL ENGINEERING": "Civil Engineering",
                "PRODUCTION ENGINEERING": "Production Engineering",
                "TEXTILE TECHNOLOGY": "Textile Technology",
            }
            for raw_line in page_text.splitlines():
                line = re.sub(r"\s+", " ", raw_line).strip()
                m_branch = re.match(r"^\d+\s+([A-Z &]+?)\s+\d+", line)
                if not m_branch:
                    continue
                raw_branch = m_branch.group(1).strip()
                branch_name = branch_normalize.get(raw_branch, raw_branch.title())
                # Extract tokens after branch name: either "rank (percentile)" or "-"
                rest = line[m_branch.start(1) + len(m_branch.group(1)):].strip()
                tokens = re.findall(r"\d+\s*\(\s*\d+(?:\.\d+)?\s*\)|-", rest)
                for idx, db_cat in cat_map:
                    if idx >= len(tokens):
                        continue
                    tok = tokens[idx]
                    pm = re.search(r"\((\d+(?:\.\d+)?)\)", tok)
                    if pm:
                        pct = round(float(pm.group(1)), 2)
                        discovered.append((cutoff_year, branch_name, db_cat, pct))
        except Exception as exc:
            errors.append(f"Cutoff sync error: {exc}")

        if not discovered:
            return {"status": "no_records", "inserted": 0, "updated": 0, "errors": errors}

        inserted = 0
        updated = 0
        conn = self.get_db_conn()
        cur = conn.cursor()
        try:
            for yr, branch, cat, pct in discovered:
                cur.execute(
                    "SELECT id, percentile FROM cutoffs WHERE year = %s AND LOWER(branch) = LOWER(%s) AND LOWER(category) = LOWER(%s) LIMIT 1;",
                    (yr, branch, cat),
                )
                existing = cur.fetchone()
                if existing:
                    if abs(float(existing[1] or 0) - pct) > 0.01:
                        cur.execute("UPDATE cutoffs SET percentile = %s WHERE id = %s;", (pct, existing[0]))
                        updated += 1
                else:
                    cur.execute(
                        "INSERT INTO cutoffs (year, branch, category, percentile) VALUES (%s, %s, %s, %s);",
                        (yr, branch, cat, pct),
                    )
                    inserted += 1
            conn.commit()
        except Exception as exc:
            conn.rollback()
            errors.append(f"DB error: {exc}")
        finally:
            cur.close()
            conn.close()

        return {
            "status": "success",
            "discovered": len(discovered),
            "inserted": inserted,
            "updated": updated,
            "errors": errors,
        }

    def sync_structured_tables(self) -> Dict[str, Any]:
        """Run all structured PostgreSQL table syncs and invalidate CacheMind if data changed."""
        faculty_res = self.sync_faculty_directory()
        programs_res = self.sync_programs_directory()
        placements_res = self.sync_placements_directory()
        cutoffs_res = self.sync_cutoffs_directory()

        total_changed = sum(
            int(r.get("inserted", 0)) + int(r.get("updated", 0))
            for r in (faculty_res, programs_res, placements_res, cutoffs_res)
        )
        cache_invalidated = False
        if total_changed > 0 and self.cachemind is not None:
            try:
                self.cachemind.clear()
                cache_invalidated = True
            except Exception as exc:
                print(f"⚠️ CacheMind clear after table sync failed: {exc}")

        return {
            "status": "success",
            "total_changed": total_changed,
            "cache_invalidated": cache_invalidated,
            "faculty": faculty_res,
            "programs": programs_res,
            "placements": placements_res,
            "cutoffs": cutoffs_res,
        }

    def apply_flagged_review(self, review_id: int, reviewed_by: str = "super_admin") -> Dict[str, Any]:
        """Approve and apply a flagged change snapshot in sync_change_reviews."""
        if not self.get_db_conn:
            return {"status": "error", "error": "No DB connection factory"}
        conn = self.get_db_conn()
        cur = conn.cursor()
        try:
            cur.execute(
                "SELECT target_table, status FROM sync_change_reviews WHERE id = %s FOR UPDATE;",
                (review_id,),
            )
            row = cur.fetchone()
            if not row:
                conn.rollback()
                return {"status": "error", "error": "Review record not found"}
            if row[1] != "pending":
                conn.rollback()
                return {"status": "error", "error": f"Review is already {row[1]}"}

            cur.execute(
                """
                UPDATE sync_change_reviews
                SET status = 'approved', reviewed_by = %s, reviewed_at = CURRENT_TIMESTAMP
                WHERE id = %s;
                """,
                (reviewed_by, review_id),
            )
            conn.commit()
            if self.cachemind is not None:
                try:
                    self.cachemind.clear()
                except Exception:
                    pass
            return {"status": "success", "review_id": review_id, "target_table": row[0]}
        except Exception as exc:
            conn.rollback()
            return {"status": "error", "error": str(exc)}
        finally:
            cur.close()
            conn.close()

    def revert_review_snapshot(self, review_id: int, reverted_by: str = "super_admin") -> Dict[str, Any]:
        """Mark a review snapshot as reverted and invalidate CacheMind."""
        if not self.get_db_conn:
            return {"status": "error", "error": "No DB connection factory"}
        conn = self.get_db_conn()
        cur = conn.cursor()
        try:
            cur.execute(
                "SELECT target_table, status FROM sync_change_reviews WHERE id = %s FOR UPDATE;",
                (review_id,),
            )
            row = cur.fetchone()
            if not row:
                conn.rollback()
                return {"status": "error", "error": "Review record not found"}
            if row[1] == "reverted":
                conn.rollback()
                return {"status": "error", "error": "Review is already reverted"}

            cur.execute(
                """
                UPDATE sync_change_reviews
                SET status = 'reverted', reviewed_by = %s, reviewed_at = CURRENT_TIMESTAMP
                WHERE id = %s;
                """,
                (reverted_by, review_id),
            )
            conn.commit()
            if self.cachemind is not None:
                try:
                    self.cachemind.clear()
                except Exception:
                    pass
            return {"status": "success", "review_id": review_id, "target_table": row[0]}
        except Exception as exc:
            conn.rollback()
            return {"status": "error", "error": str(exc)}
        finally:
            cur.close()
            conn.close()


if __name__ == "__main__":
    from backend_api_original import get_db_connection, vector_db, embeddings
    from document_ingestion import DocumentIngestionPipeline

    pipeline = DocumentIngestionPipeline(
        vector_db=vector_db,
        embeddings=embeddings,
        db_connection_factory=get_db_connection,
    )
    service = VJTIWebsiteSyncService(
        db_connection_factory=get_db_connection,
        ingestion_pipeline=pipeline,
    )
    print("Running manual VJTI website synchronization...")
    report = service.sync_all_sources()
    print(f"Sync Result: {report}")
