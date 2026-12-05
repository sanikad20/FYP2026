import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import {
  Activity,
  ArrowLeft,
  CheckCircle2,
  Database,
  LogOut,
  RefreshCw,
  Shield,
  UserPlus,
  Users,
  XCircle,
} from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Badge } from "@/components/ui/badge";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  approveSyncReview,
  createAdminInvitation,
  getCurrentUser,
  getSuperAdminAuditLogs,
  getSyncHistory,
  getSyncReviews,
  getSyncSources,
  getSystemMonitoring,
  listAdminInvitations,
  listSuperAdminAdmins,
  logout,
  rejectSyncReview,
  revertSyncReview,
  runAllSync,
  runSourceSync,
  runTablesSync,
  toggleSyncSource,
  updateAdminStatus,
  type AdminAccount,
  type AdminInvitation,
  type AuditLogItem,
  type AuthenticatedUser,
  type SyncHistoryItem,
  type SyncReviewItem,
  type SyncSource,
} from "@/lib/chatApi";

const SuperAdmin = () => {
  const navigate = useNavigate();
  const [currentUser, setCurrentUser] = useState<AuthenticatedUser | null>(null);
  const [authChecked, setAuthChecked] = useState(false);

  const [admins, setAdmins] = useState<AdminAccount[]>([]);
  const [adminSearch, setAdminSearch] = useState("");
  const [invitations, setInvitations] = useState<AdminInvitation[]>([]);
  const [inviteName, setInviteName] = useState("");
  const [inviteEmail, setInviteEmail] = useState("");
  const [devInviteUrl, setDevInviteUrl] = useState<string | null>(null);
  const [inviting, setInviting] = useState(false);

  const [sources, setSources] = useState<SyncSource[]>([]);
  const [history, setHistory] = useState<SyncHistoryItem[]>([]);
  const [reviews, setReviews] = useState<SyncReviewItem[]>([]);
  const [syncing, setSyncing] = useState(false);

  const [monitoring, setMonitoring] = useState<Record<string, unknown> | null>(null);
  const [auditLogs, setAuditLogs] = useState<AuditLogItem[]>([]);

  const loadAllData = useCallback(async (search = "") => {
    try {
      const [adm, inv, src, hist, rev, mon, logs] = await Promise.all([
        listSuperAdminAdmins(search),
        listAdminInvitations(),
        getSyncSources(),
        getSyncHistory(20),
        getSyncReviews(),
        getSystemMonitoring(),
        getSuperAdminAuditLogs(50),
      ]);
      setAdmins(adm);
      setInvitations(inv);
      setSources(src);
      setHistory(hist);
      setReviews(rev);
      setMonitoring(mon);
      setAuditLogs(logs);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Failed to load Super Admin data.");
    }
  }, []);

  useEffect(() => {
    getCurrentUser()
      .then((user) => {
        if (!user || user.role !== "super_admin") {
          toast.error("Super Admin privileges are required.");
          navigate("/admin-login", { replace: true });
          return;
        }
        setCurrentUser(user);
        setAuthChecked(true);
        void loadAllData();
      })
      .catch(() => {
        navigate("/admin-login", { replace: true });
      });
  }, [navigate, loadAllData]);

  const handleInviteSubmit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    setInviting(true);
    setDevInviteUrl(null);
    try {
      const res = await createAdminInvitation(inviteName.trim(), inviteEmail.trim());
      if (res.email_delivered) {
        toast.success(`Invitation sent to ${inviteEmail.trim()}.`);
      } else {
        toast.warning(res.delivery_message || "Email delivery unavailable.");
        if (res.dev_invitation_url) {
          setDevInviteUrl(res.dev_invitation_url);
        }
      }
      setInviteName("");
      setInviteEmail("");
      await loadAllData(adminSearch);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Failed to create invitation.");
    } finally {
      setInviting(false);
    }
  };

  const handleToggleAdmin = async (admin: AdminAccount) => {
    try {
      await updateAdminStatus(admin.id, !admin.is_active);
      toast.success(`${admin.username} ${admin.is_active ? "deactivated" : "activated"}.`);
      await loadAllData(adminSearch);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Failed to update admin status.");
    }
  };

  const handleSyncAll = async () => {
    setSyncing(true);
    try {
      await runAllSync();
      toast.success("Full VJTI synchronization completed.");
      await loadAllData(adminSearch);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Synchronization failed.");
    } finally {
      setSyncing(false);
    }
  };

  const handleSyncTables = async () => {
    setSyncing(true);
    try {
      await runTablesSync();
      toast.success("Structured VJTI tables synchronized.");
      await loadAllData(adminSearch);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Table sync failed.");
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
        <p className="text-sm text-muted-foreground">Verifying Super Admin session...</p>
      </main>
    );
  }

  const pgMon = (monitoring?.postgresql as { connected?: boolean; error?: string } | undefined) || {};
  const redisMon = (monitoring?.redis as { connected?: boolean } | undefined) || {};
  const chromaMon = (monitoring?.chromadb as { connected?: boolean; chunk_count?: number } | undefined) || {};
  const syncMon = (monitoring?.sync as {
    scheduler_running?: boolean;
    next_scheduled_sync?: string | null;
    last_sync?: { completed_at?: string | null; status?: string } | null;
  } | undefined) || {};
  const failedJobs = (monitoring?.failed_ingestion_jobs as Array<{
    id: number;
    file_name: string;
    status: string;
    error_message: string | null;
  }> | undefined) || [];

  return (
    <main className="mx-auto max-w-7xl space-y-6 p-4 md:p-8">
      <header className="flex flex-wrap items-center justify-between gap-4 border-b pb-4">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-lg bg-primary/10">
            <Shield className="h-5 w-5 text-primary" />
          </div>
          <div>
            <h1 className="text-2xl font-bold tracking-tight">Super Admin Console</h1>
            <p className="text-sm text-muted-foreground">
              Signed in as <span className="font-medium text-foreground">{currentUser.username}</span> (super_admin)
            </p>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <Button variant="outline" size="sm" asChild>
            <Link to="/">
              <ArrowLeft className="mr-1.5 h-4 w-4" />
              Campus Chat
            </Link>
          </Button>
          <Button variant="outline" size="sm" onClick={() => void loadAllData(adminSearch)}>
            <RefreshCw className="mr-1.5 h-4 w-4" />
            Refresh
          </Button>
          <Button variant="destructive" size="sm" onClick={() => void handleLogout()}>
            <LogOut className="mr-1.5 h-4 w-4" />
            Sign Out
          </Button>
        </div>
      </header>

      <Tabs defaultValue="admins" className="space-y-4">
        <TabsList>
          <TabsTrigger value="admins">
            <Users className="mr-1.5 h-4 w-4" />
            Admin Management
          </TabsTrigger>
          <TabsTrigger value="sync">
            <Database className="mr-1.5 h-4 w-4" />
            Data Synchronization
          </TabsTrigger>
          <TabsTrigger value="monitoring">
            <Activity className="mr-1.5 h-4 w-4" />
            System Monitoring & Audit
          </TabsTrigger>
        </TabsList>

        {/* A. Admin Management */}
        <TabsContent value="admins" className="space-y-6">
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2">
                <UserPlus className="h-5 w-5" />
                Invite New Administrator
              </CardTitle>
              <CardDescription>
                Generate a single-use, 24-hour invitation link. The invited admin sets their own password.
              </CardDescription>
            </CardHeader>
            <CardContent>
              <form className="grid gap-4 md:grid-cols-3" onSubmit={handleInviteSubmit}>
                <div className="space-y-1.5">
                  <Label htmlFor="inv-name">Full Name</Label>
                  <Input
                    id="inv-name"
                    placeholder="Prof. A. B. Kulkarni"
                    value={inviteName}
                    onChange={(e) => setInviteName(e.target.value)}
                    required
                    disabled={inviting}
                  />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="inv-email">Official Email</Label>
                  <Input
                    id="inv-email"
                    type="email"
                    placeholder="admin@vjti.ac.in"
                    value={inviteEmail}
                    onChange={(e) => setInviteEmail(e.target.value)}
                    required
                    disabled={inviting}
                  />
                </div>
                <div className="flex items-end">
                  <Button type="submit" className="w-full" disabled={inviting}>
                    {inviting ? "Sending Invitation..." : "Send Admin Invitation"}
                  </Button>
                </div>
              </form>
              {devInviteUrl && (
                <div className="mt-4 rounded-md border bg-muted p-3 text-xs">
                  <p className="font-semibold">Development Invitation Link (SMTP not configured):</p>
                  <code className="mt-1 block break-all">{devInviteUrl}</code>
                </div>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="flex flex-row items-center justify-between gap-4">
              <div>
                <CardTitle>Administrator Accounts ({admins.length})</CardTitle>
                <CardDescription>Manage active and deactivated admin accounts.</CardDescription>
              </div>
              <div className="flex gap-2">
                <Input
                  placeholder="Search username, name, email..."
                  value={adminSearch}
                  onChange={(e) => setAdminSearch(e.target.value)}
                  className="w-64"
                />
                <Button variant="secondary" onClick={() => void loadAllData(adminSearch)}>
                  Search
                </Button>
              </div>
            </CardHeader>
            <CardContent className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead>
                  <tr className="border-b text-muted-foreground">
                    <th className="py-2 pr-3">Username</th>
                    <th className="py-2 pr-3">Full Name</th>
                    <th className="py-2 pr-3">Email</th>
                    <th className="py-2 pr-3">Role</th>
                    <th className="py-2 pr-3">Status</th>
                    <th className="py-2 pr-3">Created By</th>
                    <th className="py-2 pr-3">Created</th>
                    <th className="py-2 text-right">Action</th>
                  </tr>
                </thead>
                <tbody>
                  {admins.map((a) => (
                    <tr key={a.id} className="border-b last:border-0">
                      <td className="py-2 pr-3 font-medium">{a.username}</td>
                      <td className="py-2 pr-3">{a.full_name || "—"}</td>
                      <td className="py-2 pr-3">{a.email || "—"}</td>
                      <td className="py-2 pr-3">
                        <Badge variant={a.role === "super_admin" ? "default" : "secondary"}>
                          {a.role}
                        </Badge>
                      </td>
                      <td className="py-2 pr-3">
                        <Badge variant={a.is_active ? "outline" : "destructive"}>
                          {a.is_active ? "Active" : "Deactivated"}
                        </Badge>
                      </td>
                      <td className="py-2 pr-3">{a.created_by || "—"}</td>
                      <td className="py-2 pr-3 text-xs text-muted-foreground">
                        {a.created_at ? new Date(a.created_at).toLocaleDateString() : "—"}
                      </td>
                      <td className="py-2 text-right">
                        <Button
                          size="sm"
                          variant={a.is_active ? "outline" : "default"}
                          onClick={() => void handleToggleAdmin(a)}
                        >
                          {a.is_active ? "Deactivate" : "Activate"}
                        </Button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Recent Admin Invitations</CardTitle>
            </CardHeader>
            <CardContent className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead>
                  <tr className="border-b text-muted-foreground">
                    <th className="py-2 pr-3">Name</th>
                    <th className="py-2 pr-3">Email</th>
                    <th className="py-2 pr-3">Invited By</th>
                    <th className="py-2 pr-3">Status</th>
                    <th className="py-2 pr-3">Expires</th>
                  </tr>
                </thead>
                <tbody>
                  {invitations.map((inv) => (
                    <tr key={inv.id} className="border-b last:border-0">
                      <td className="py-2 pr-3">{inv.full_name}</td>
                      <td className="py-2 pr-3">{inv.email}</td>
                      <td className="py-2 pr-3">{inv.invited_by || "—"}</td>
                      <td className="py-2 pr-3">
                        <Badge variant="outline">{inv.status}</Badge>
                      </td>
                      <td className="py-2 pr-3 text-xs text-muted-foreground">
                        {inv.expires_at ? new Date(inv.expires_at).toLocaleString() : "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </CardContent>
          </Card>
        </TabsContent>

        {/* B. Data Synchronization */}
        <TabsContent value="sync" className="space-y-6">
          <div className="flex flex-wrap gap-3">
            <Button onClick={() => void handleSyncAll()} disabled={syncing}>
              <RefreshCw className="mr-1.5 h-4 w-4" />
              {syncing ? "Synchronizing..." : "Sync All Now"}
            </Button>
            <Button variant="secondary" onClick={() => void handleSyncTables()} disabled={syncing}>
              Sync Structured Tables Now
            </Button>
          </div>

          <Card>
            <CardHeader>
              <CardTitle>Official VJTI Synchronization Sources</CardTitle>
              <CardDescription>Enable/disable individual sources or trigger a source sync.</CardDescription>
            </CardHeader>
            <CardContent className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead>
                  <tr className="border-b text-muted-foreground">
                    <th className="py-2 pr-3">Source</th>
                    <th className="py-2 pr-3">Category</th>
                    <th className="py-2 pr-3">Status</th>
                    <th className="py-2 pr-3">Last Checked</th>
                    <th className="py-2 text-right">Controls</th>
                  </tr>
                </thead>
                <tbody>
                  {sources.map((s) => (
                    <tr key={s.id} className="border-b last:border-0">
                      <td className="py-2 pr-3">
                        <div className="font-medium">{s.name}</div>
                        <div className="text-xs text-muted-foreground">{s.source_url}</div>
                      </td>
                      <td className="py-2 pr-3">{s.category}</td>
                      <td className="py-2 pr-3">
                        <Badge variant={s.last_status === "failed" ? "destructive" : "outline"}>
                          {s.last_status || "never_run"}
                        </Badge>
                      </td>
                      <td className="py-2 pr-3 text-xs text-muted-foreground">
                        {s.last_checked_at ? new Date(s.last_checked_at).toLocaleString() : "Never"}
                      </td>
                      <td className="py-2 text-right space-x-2">
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={async () => {
                            await toggleSyncSource(s.id, !s.is_enabled);
                            await loadAllData(adminSearch);
                          }}
                        >
                          {s.is_enabled ? "Disable" : "Enable"}
                        </Button>
                        <Button
                          size="sm"
                          onClick={async () => {
                            await runSourceSync(s.id);
                            toast.success(`Synced ${s.name}`);
                            await loadAllData(adminSearch);
                          }}
                        >
                          Sync Now
                        </Button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Flagged Data Changes & Version Reviews</CardTitle>
            </CardHeader>
            <CardContent className="overflow-x-auto">
              {reviews.length === 0 ? (
                <p className="text-sm text-muted-foreground">No flagged changes pending review.</p>
              ) : (
                <table className="w-full text-left text-sm">
                  <thead>
                    <tr className="border-b text-muted-foreground">
                      <th className="py-2 pr-3">Table</th>
                      <th className="py-2 pr-3">Summary</th>
                      <th className="py-2 pr-3">Status</th>
                      <th className="py-2 text-right">Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {reviews.map((r) => (
                      <tr key={r.id} className="border-b last:border-0">
                        <td className="py-2 pr-3 font-medium">{r.target_table}</td>
                        <td className="py-2 pr-3">{r.summary}</td>
                        <td className="py-2 pr-3">
                          <Badge variant="outline">{r.status}</Badge>
                        </td>
                        <td className="py-2 text-right space-x-2">
                          {r.status === "pending" && (
                            <>
                              <Button
                                size="sm"
                                onClick={async () => {
                                  await approveSyncReview(r.id);
                                  await loadAllData(adminSearch);
                                }}
                              >
                                Approve
                              </Button>
                              <Button
                                size="sm"
                                variant="destructive"
                                onClick={async () => {
                                  await rejectSyncReview(r.id);
                                  await loadAllData(adminSearch);
                                }}
                              >
                                Reject
                              </Button>
                            </>
                          )}
                          {r.status === "approved" && (
                            <Button
                              size="sm"
                              variant="outline"
                              onClick={async () => {
                                await revertSyncReview(r.id);
                                await loadAllData(adminSearch);
                              }}
                            >
                              Revert
                            </Button>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Synchronization History</CardTitle>
            </CardHeader>
            <CardContent className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead>
                  <tr className="border-b text-muted-foreground">
                    <th className="py-2 pr-3">Source</th>
                    <th className="py-2 pr-3">Status</th>
                    <th className="py-2 pr-3">Found / Downloaded / Updated</th>
                    <th className="py-2 pr-3">Completed</th>
                  </tr>
                </thead>
                <tbody>
                  {history.map((h) => (
                    <tr key={h.id} className="border-b last:border-0">
                      <td className="py-2 pr-3">{h.source_name}</td>
                      <td className="py-2 pr-3">
                        <Badge variant={h.status === "failed" ? "destructive" : "outline"}>{h.status}</Badge>
                      </td>
                      <td className="py-2 pr-3">
                        {h.docs_found} / {h.docs_downloaded} / {h.docs_updated}
                      </td>
                      <td className="py-2 pr-3 text-xs text-muted-foreground">
                        {h.completed_at ? new Date(h.completed_at).toLocaleString() : "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </CardContent>
          </Card>
        </TabsContent>

        {/* C. System Monitoring & Audit Logs */}
        <TabsContent value="monitoring" className="space-y-6">
          <div className="grid gap-4 md:grid-cols-3">
            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="text-base">PostgreSQL</CardTitle>
              </CardHeader>
              <CardContent className="flex items-center gap-2">
                {pgMon.connected ? (
                  <CheckCircle2 className="h-5 w-5 text-green-600" />
                ) : (
                  <XCircle className="h-5 w-5 text-red-600" />
                )}
                <span>{pgMon.connected ? "Connected" : pgMon.error || "Disconnected"}</span>
              </CardContent>
            </Card>
            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="text-base">Redis</CardTitle>
              </CardHeader>
              <CardContent className="flex items-center gap-2">
                {redisMon.connected ? (
                  <CheckCircle2 className="h-5 w-5 text-green-600" />
                ) : (
                  <XCircle className="h-5 w-5 text-amber-600" />
                )}
                <span>{redisMon.connected ? "Connected" : "In-memory fallback"}</span>
              </CardContent>
            </Card>
            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="text-base">ChromaDB</CardTitle>
              </CardHeader>
              <CardContent className="flex items-center gap-2">
                {chromaMon.connected ? (
                  <CheckCircle2 className="h-5 w-5 text-green-600" />
                ) : (
                  <XCircle className="h-5 w-5 text-red-600" />
                )}
                <span>{chromaMon.connected ? `${chromaMon.chunk_count ?? 0} chunks` : "Unavailable"}</span>
              </CardContent>
            </Card>
          </div>

          <Card>
            <CardHeader>
              <CardTitle>Scheduler & Failed Jobs</CardTitle>
            </CardHeader>
            <CardContent className="space-y-2 text-sm">
              <p>
                <strong>Scheduler Running:</strong> {syncMon.scheduler_running ? "Yes" : "No"}
              </p>
              <p>
                <strong>Last Successful Sync:</strong>{" "}
                {syncMon.last_sync?.completed_at
                  ? new Date(syncMon.last_sync.completed_at).toLocaleString()
                  : "None recorded"}
              </p>
              <p>
                <strong>Next Scheduled Sync:</strong>{" "}
                {syncMon.next_scheduled_sync
                  ? new Date(syncMon.next_scheduled_sync).toLocaleString()
                  : "Not scheduled"}
              </p>
              {failedJobs.length > 0 && (
                <div className="pt-2">
                  <p className="font-semibold text-destructive">Failed Ingestion Jobs:</p>
                  <ul className="list-disc pl-5">
                    {failedJobs.map((j) => (
                      <li key={j.id}>
                        {j.file_name} ({j.status}): {j.error_message || "Unknown error"}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Administrative Audit Logs</CardTitle>
            </CardHeader>
            <CardContent className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead>
                  <tr className="border-b text-muted-foreground">
                    <th className="py-2 pr-3">Actor</th>
                    <th className="py-2 pr-3">Action</th>
                    <th className="py-2 pr-3">Target</th>
                    <th className="py-2 pr-3">Time</th>
                  </tr>
                </thead>
                <tbody>
                  {auditLogs.map((l) => (
                    <tr key={l.id} className="border-b last:border-0">
                      <td className="py-2 pr-3 font-medium">
                        {l.actor_username || "system"} ({l.actor_role || "—"})
                      </td>
                      <td className="py-2 pr-3">
                        <Badge variant="outline">{l.action}</Badge>
                      </td>
                      <td className="py-2 pr-3 text-xs">
                        {l.target_type}:{l.target_id}
                      </td>
                      <td className="py-2 pr-3 text-xs text-muted-foreground">
                        {l.created_at ? new Date(l.created_at).toLocaleString() : "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </CardContent>
          </Card>
        </TabsContent>
      </Tabs>
    </main>
  );
};

export default SuperAdmin;
