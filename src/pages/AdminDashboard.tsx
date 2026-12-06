import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import {
  ArrowLeft,
  Database,
  FileText,
  LogOut,
  RefreshCw,
  ShieldCheck,
  Zap,
} from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  getCurrentUser,
  getSyncHistory,
  getSyncSources,
  logout,
  runAllSync,
  type AuthenticatedUser,
  type SyncHistoryItem,
  type SyncSource,
} from "@/lib/chatApi";

const API_BASE_URL = `${window.location.protocol}//${window.location.hostname}:5000`;

interface AdminDoc {
  id: number;
  title: string;
  doc_code: string;
  approval_status: string;
  is_active: boolean;
  upload_source: string;
  created_at: string | null;
}

const AdminDashboard = () => {
  const navigate = useNavigate();
  const [currentUser, setCurrentUser] = useState<AuthenticatedUser | null>(null);
  const [authChecked, setAuthChecked] = useState(false);

  const [docs, setDocs] = useState<AdminDoc[]>([]);
  const [sources, setSources] = useState<SyncSource[]>([]);
  const [history, setHistory] = useState<SyncHistoryItem[]>([]);
  const [prefetchStats, setPrefetchStats] = useState<Record<string, unknown> | null>(null);
  const [cacheStats, setCacheStats] = useState<Record<string, unknown> | null>(null);
  const [syncing, setSyncing] = useState(false);

  const loadData = useCallback(async () => {
    try {
      const [src, hist, docsRes, prefRes, cacheRes] = await Promise.all([
        getSyncSources(),
        getSyncHistory(15),
        fetch(`${API_BASE_URL}/api/admin/documents?limit=30`, { credentials: "include" }),
        fetch(`${API_BASE_URL}/api/cache/prefetch/stats`, { credentials: "include" }),
        fetch(`${API_BASE_URL}/api/cache/stats`, { credentials: "include" }),
      ]);
      setSources(src);
      setHistory(hist);
      if (docsRes.ok) {
        const d = (await docsRes.json()) as { documents?: AdminDoc[] };
        setDocs(d.documents || []);
      }
      if (prefRes.ok) {
        setPrefetchStats((await prefRes.json()) as Record<string, unknown>);
      }
      if (cacheRes.ok) {
        setCacheStats((await cacheRes.json()) as Record<string, unknown>);
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Failed to load admin data.");
    }
  }, []);

  useEffect(() => {
    getCurrentUser()
      .then((user) => {
        if (!user || (user.role !== "admin" && user.role !== "super_admin")) {
          toast.error("Administrator privileges required.");
          navigate("/admin-login", { replace: true });
          return;
        }
        setCurrentUser(user);
        setAuthChecked(true);
        void loadData();
      })
      .catch(() => {
        navigate("/admin-login", { replace: true });
      });
  }, [navigate, loadData]);

  const handleDocAction = async (docId: number, action: "approve" | "reject" | "archive") => {
    const res = await fetch(`${API_BASE_URL}/api/admin/documents/${docId}/${action}`, {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    if (res.ok) {
      toast.success(`Document ${action}d.`);
      await loadData();
    } else {
      toast.error(`Failed to ${action} document.`);
    }
  };

  const handleSyncAll = async () => {
    setSyncing(true);
    try {
      await runAllSync();
      toast.success("Synchronization completed.");
      await loadData();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Synchronization failed.");
    } finally {
      setSyncing(false);
    }
  };

  const handleLogout = async () => {
    await logout();
    navigate("/admin-login", { replace: true });
  };

  if (!authChecked || !currentUser) {
    return (
      <main className="flex min-h-screen items-center justify-center p-6">
        <p className="text-sm text-muted-foreground">Verifying Admin session...</p>
      </main>
    );
  }

  return (
    <main className="mx-auto max-w-7xl space-y-6 p-4 md:p-8">
      <header className="flex flex-wrap items-center justify-between gap-4 border-b pb-4">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-lg bg-primary/10">
            <ShieldCheck className="h-5 w-5 text-primary" />
          </div>
          <div>
            <h1 className="text-2xl font-bold tracking-tight">Admin Dashboard</h1>
            <p className="text-sm text-muted-foreground">
              Signed in as <span className="font-medium text-foreground">{currentUser.username}</span> ({currentUser.role})
            </p>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <Button variant="outline" size="sm" asChild>
            <Link to="/">
              <ArrowLeft className="mr-1.5 h-4 w-4" />
              Campus Chat & Map
            </Link>
          </Button>
          {currentUser.role === "super_admin" && (
            <Button variant="secondary" size="sm" asChild>
              <Link to="/super-admin">Super Admin Console</Link>
            </Button>
          )}
          <Button variant="outline" size="sm" onClick={() => void loadData()}>
            <RefreshCw className="mr-1.5 h-4 w-4" />
            Refresh
          </Button>
          <Button variant="destructive" size="sm" onClick={() => void handleLogout()}>
            <LogOut className="mr-1.5 h-4 w-4" />
            Sign Out
          </Button>
        </div>
      </header>

      <Tabs defaultValue="documents" className="space-y-4">
        <TabsList>
          <TabsTrigger value="documents">
            <FileText className="mr-1.5 h-4 w-4" />
            Documents ({docs.length})
          </TabsTrigger>
          <TabsTrigger value="sync">
            <Database className="mr-1.5 h-4 w-4" />
            Sync Monitoring
          </TabsTrigger>
          <TabsTrigger value="cache">
            <Zap className="mr-1.5 h-4 w-4" />
            CacheMind & Prefetch
          </TabsTrigger>
        </TabsList>

        <TabsContent value="documents">
          <Card>
            <CardHeader>
              <CardTitle>Campus Knowledge Base Documents</CardTitle>
              <CardDescription>Approve, reject, or archive ingested VJTI documents.</CardDescription>
            </CardHeader>
            <CardContent className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead>
                  <tr className="border-b text-muted-foreground">
                    <th className="py-2 pr-3">Title</th>
                    <th className="py-2 pr-3">Source</th>
                    <th className="py-2 pr-3">Status</th>
                    <th className="py-2 text-right">Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {docs.map((d) => (
                    <tr key={d.id} className="border-b last:border-0">
                      <td className="py-2 pr-3 font-medium">{d.title}</td>
                      <td className="py-2 pr-3">{d.upload_source}</td>
                      <td className="py-2 pr-3">
                        <Badge variant={d.approval_status === "approved" ? "outline" : "secondary"}>
                          {d.approval_status}
                        </Badge>
                      </td>
                      <td className="py-2 text-right space-x-2">
                        {d.approval_status !== "approved" && (
                          <Button size="sm" onClick={() => void handleDocAction(d.id, "approve")}>
                            Approve
                          </Button>
                        )}
                        {d.approval_status === "pending" && (
                          <Button size="sm" variant="destructive" onClick={() => void handleDocAction(d.id, "reject")}>
                            Reject
                          </Button>
                        )}
                        <Button size="sm" variant="outline" onClick={() => void handleDocAction(d.id, "archive")}>
                          Archive
                        </Button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="sync" className="space-y-4">
          <Button onClick={() => void handleSyncAll()} disabled={syncing}>
            <RefreshCw className="mr-1.5 h-4 w-4" />
            {syncing ? "Synchronizing..." : "Trigger Sync Now"}
          </Button>
          <Card>
            <CardHeader>
              <CardTitle>Configured VJTI Sources</CardTitle>
            </CardHeader>
            <CardContent className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead>
                  <tr className="border-b text-muted-foreground">
                    <th className="py-2 pr-3">Source</th>
                    <th className="py-2 pr-3">Category</th>
                    <th className="py-2 pr-3">Status</th>
                    <th className="py-2 pr-3">Last Checked</th>
                  </tr>
                </thead>
                <tbody>
                  {sources.map((s) => (
                    <tr key={s.id} className="border-b last:border-0">
                      <td className="py-2 pr-3 font-medium">{s.name}</td>
                      <td className="py-2 pr-3">{s.category}</td>
                      <td className="py-2 pr-3">
                        <Badge variant="outline">{s.last_status || "never_run"}</Badge>
                      </td>
                      <td className="py-2 pr-3 text-xs text-muted-foreground">
                        {s.last_checked_at ? new Date(s.last_checked_at).toLocaleString() : "Never"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Recent Sync History</CardTitle>
            </CardHeader>
            <CardContent className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead>
                  <tr className="border-b text-muted-foreground">
                    <th className="py-2 pr-3">Source</th>
                    <th className="py-2 pr-3">Status</th>
                    <th className="py-2 pr-3">Found / Downloaded / Updated</th>
                  </tr>
                </thead>
                <tbody>
                  {history.map((h) => (
                    <tr key={h.id} className="border-b last:border-0">
                      <td className="py-2 pr-3">{h.source_name}</td>
                      <td className="py-2 pr-3">{h.status}</td>
                      <td className="py-2 pr-3">
                        {h.docs_found} / {h.docs_downloaded} / {h.docs_updated}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="cache" className="grid gap-4 md:grid-cols-2">
          <Card>
            <CardHeader>
              <CardTitle>CacheMind Semantic Cache</CardTitle>
            </CardHeader>
            <CardContent>
              <pre className="overflow-auto rounded bg-muted p-3 text-xs">
                {JSON.stringify(cacheStats, null, 2)}
              </pre>
            </CardContent>
          </Card>
          <Card>
            <CardHeader>
              <CardTitle>Predictive Prefetching Engine</CardTitle>
            </CardHeader>
            <CardContent>
              <pre className="overflow-auto rounded bg-muted p-3 text-xs">
                {JSON.stringify(prefetchStats, null, 2)}
              </pre>
            </CardContent>
          </Card>
        </TabsContent>
      </Tabs>
    </main>
  );
};

export default AdminDashboard;
