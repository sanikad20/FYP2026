import { useState, useEffect, useRef } from "react";
import { Link } from "react-router-dom";
import { Bot, LogOut, Moon, Sun, FileText, Download, ExternalLink, ShieldCheck } from "lucide-react";
import { useTheme } from "@/components/ThemeProvider";
import { Button } from "@/components/ui/button";
import MessageBubble from "@/components/chat/MessageBubble";
import TypingIndicator from "@/components/chat/TypingIndicator";
import MapPreviewCard from "@/components/chat/MapPreviewCard";
import FacultyCarousel from "@/components/chat/FacultyCarousel";
import PlacementChart from "@/components/chat/PlacementChart";
import ChatInput from "@/components/chat/ChatInput";
import CampusMapPanel from "@/components/campus/CampusMapPanel";
import { AppSidebar } from "@/components/AppSidebar";
import { SidebarProvider, SidebarTrigger } from "@/components/ui/sidebar";
import {
  checkHealth,
  getCurrentUser,
  logout,
  sendMessage,
  type CampusMapAction,
  type ExternalLink as ExternalLinkType,
  type FacultyRecord,
  type PlacementRecord,
  type AuthenticatedUser,
  type NavigationData,
} from "@/lib/chatApi";
import { toast } from "sonner";

interface Message {
  id: string;
  type: "text" | "quick-reply" | "map" | "faculty" | "placements" | "pdf" | "navigation";
  content?: string;
  isUser: boolean;
  sourceFile?: string;
  servePdf?: string;
  servePdfPath?: string;
  navigation?: NavigationData;
  externalLink?: ExternalLinkType;
  faculty?: FacultyRecord[];
  placements?: PlacementRecord[];
}

const buildPdfUrl = (filename: string, filepath?: string) => {
  if (!filepath?.trim()) {
    return `http://localhost:5000/docs/${encodeURIComponent(filename)}`;
  }

  // Normalize slashes for Windows paths.
  const normalized = filepath.replace(/\\/g, "/").trim();

  // If backend already sends a web path, use it directly.
  if (normalized.startsWith("/docs/")) {
    return `http://localhost:5000${normalized}`;
  }

  // If backend sends absolute disk path, extract basename and serve via /docs.
  const extractedName = normalized.split("/").pop() || filename;
  return `http://localhost:5000/docs/${encodeURIComponent(extractedName)}`;
};

const buildNavImageUrl = (imageUrl?: string | null, imageName?: string | null) => {
  if (imageUrl && imageUrl.trim()) {
    const normalized = imageUrl.trim();
    if (normalized.startsWith("http://") || normalized.startsWith("https://")) {
      return normalized;
    }
    if (normalized.startsWith("/")) {
      return `http://localhost:5000${normalized}`;
    }
    return `http://localhost:5000/${normalized}`;
  }

  if (imageName && imageName.trim()) {
    return `http://localhost:5000/nav-images/${encodeURIComponent(imageName)}`;
  }

  return "";
};

const PdfAttachmentCard = ({
  filename,
  filepath,
  caption,
}: {
  filename: string;
  filepath: string;
  caption?: string;
}) => {
  const title = filename.replace(/(\.pdf)+$/i, "").replace(/_/g, " ");
  const fileUrl = buildPdfUrl(filename, filepath);

  return (
    <div className="flex max-w-sm flex-col gap-2">
      {caption && <p className="text-sm text-muted-foreground">{caption}</p>}
      <div className="flex items-center gap-3 rounded-xl border border-border bg-card p-3 shadow-sm">
        <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg bg-red-500/10">
          <FileText className="h-5 w-5 text-red-500" />
        </div>

        <div className="min-w-0 flex-1">
          <p className="truncate text-sm font-medium">{title}</p>
          <p className="text-xs text-muted-foreground">PDF Document</p>
        </div>

        <div className="flex gap-1">
          <Button
            variant="ghost"
            size="icon"
            className="h-8 w-8"
            title="Open PDF"
            onClick={() => window.open(fileUrl, "_blank")}
          >
            <ExternalLink className="h-4 w-4" />
          </Button>
          <Button
            variant="ghost"
            size="icon"
            className="h-8 w-8"
            title="Download PDF"
            onClick={() => {
              const a = document.createElement("a");
              a.href = fileUrl;
              a.download = filename;
              a.click();
            }}
          >
            <Download className="h-4 w-4" />
          </Button>
        </div>
      </div>
    </div>
  );
};

const NavigationCard = ({
  title,
  navigation,
}: {
  title?: string;
  navigation: NavigationData;
}) => {
  return (
    <div className="flex justify-start">
      <div className="w-full max-w-2xl rounded-xl border border-border bg-card p-4 shadow-sm">
        {title && <p className="mb-3 text-sm text-muted-foreground">{title}</p>}

        <div className="space-y-4">
          {navigation.steps.map((step) => {
            const imgSrc = buildNavImageUrl(step.image_url, step.image ?? null);
            return (
              <div key={`${step.step}-${step.location}`} className="rounded-lg border border-border/70 p-3">
                <p className="text-sm font-semibold">
                  Step {step.step}: {step.location}
                </p>
                <p className="mt-1 text-sm text-muted-foreground">{step.instruction}</p>
                {imgSrc ? (
                  <img
                    src={imgSrc}
                    alt={`Step ${step.step} reference`}
                    className="mt-3 w-full rounded-md border border-border object-cover"
                    loading="lazy"
                  />
                ) : null}
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
};

const Index = () => {
  const { theme, setTheme } = useTheme();
  const messagesEndRef = useRef<HTMLDivElement>(null);
  const [backendOnline, setBackendOnline] = useState<boolean | null>(null);
  const [currentUser, setCurrentUser] = useState<AuthenticatedUser | null>(null);
  const [messages, setMessages] = useState<Message[]>([
    {
      id: "1",
      type: "text",
      content:
        "Hello! I'm your Smart Campus Assistant. I'm here to help you navigate campus, find faculty, check placement stats, and answer your questions.",
      isUser: false,
    },
  ]);
  const [isTyping, setIsTyping] = useState(false);
  const [isMapOpen, setIsMapOpen] = useState(false);
  const [mapAction, setMapAction] = useState<CampusMapAction | null>(null);

  useEffect(() => {
    checkHealth().then(setBackendOnline);
    getCurrentUser()
      .then(setCurrentUser)
      .catch(() => {
        setCurrentUser(null);
      });
  }, []);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, isTyping]);

  const handleSendMessage = async (content: string) => {
    setMessages((prev) => [
      ...prev,
      {
        id: Date.now().toString(),
        type: "text",
        content,
        isUser: true,
      },
    ]);

    setIsTyping(true);

    try {
      const response = await sendMessage(content);
      setIsTyping(false);

      if (response.map_action) {
        setMapAction(response.map_action);
        setIsMapOpen(true);
      }

      if (response.serve_pdf) {
        setMessages((prev) => [
          ...prev,
          {
            id: (Date.now() + 1).toString(),
            type: "pdf",
            content: response.reply,
            isUser: false,
            servePdf: response.serve_pdf,
            servePdfPath: response.serve_pdf_path,
          },
        ]);
      } else if (response.navigation) {
        setMessages((prev) => [
          ...prev,
          {
            id: (Date.now() + 1).toString(),
            type: "navigation",
            content: response.reply,
            isUser: false,
            navigation: response.navigation,
          },
        ]);
      } else if (response.placements && response.placements.length > 0) {
        setMessages((prev) => [
          ...prev,
          {
            id: (Date.now() + 1).toString(),
            sender: "bot",
            type: "placements",
            content: `${response.placements?.length ?? 0} placement records found:`,
            timestamp: new Date(),
            placements: response.placements,
          },
        ]);
      } else if (response.faculty && response.faculty.length > 0) {
        setMessages((prev) => [
          ...prev,
          {
            id: (Date.now() + 1).toString(),
            type: "faculty",
            content: `${response.faculty?.length ?? 0} faculty records found:`,
            isUser: false,
            faculty: response.faculty,
          },
        ]);
      } else {
        setMessages((prev) => [
          ...prev,
          {
            id: (Date.now() + 1).toString(),
            type: "text",
            content: response.reply,
            isUser: false,
            sourceFile: response.source_file,
            externalLink: response.external_link,
          },
        ]);
      }
    } catch (error) {
      setIsTyping(false);
      const errorMessage = error instanceof Error
        ? error.message
        : "Could not reach the backend. Make sure the Python server is running.";
      toast.error(errorMessage);
      setMessages((prev) => [
        ...prev,
        {
          id: (Date.now() + 1).toString(),
          type: "text",
          content: errorMessage,
          isUser: false,
        },
      ]);
    }
  };

  const handleLogout = async () => {
    try {
      await logout();
      setCurrentUser(null);
      toast.success("You have been signed out.");
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Could not sign out.");
    }
  };

  const isAdmin = currentUser?.role === "admin";

  return (
    <SidebarProvider defaultOpen={true}>
      <div className="flex min-h-screen w-full bg-transparent">
        <AppSidebar
          isAdmin={isAdmin}
          onChatSelect={() => {
            setMapAction(null);
            setIsMapOpen(false);
          }}
          onCampusMapToggle={() => {
            setMapAction(null);
            setIsMapOpen((value) => !value);
          }}
          onFacultySelect={() => {
            setIsMapOpen(false);
            if (!isTyping) {
              void handleSendMessage("Show all faculty members and departments");
            }
          }}
          onPlacementsSelect={() => {
            setIsMapOpen(false);
            if (!isTyping) {
              void handleSendMessage("Explain placement policy and eligibility criteria");
            }
          }}
          onLogout={handleLogout}
        />

        <div className="flex flex-1 flex-col">
          <header className="sticky top-0 z-10 border-b border-border/70 bg-card/60 backdrop-blur-md">
            <div className="flex items-center justify-between p-4">
              <div className="flex items-center gap-3">
                <SidebarTrigger />
                <div className="flex items-center gap-2">
                  <Bot className="h-5 w-5 text-primary" />
                  <h1 className="text-lg font-semibold tracking-tight md:text-xl">Smart Campus Assistant</h1>
                  {backendOnline !== null && (
                    <span
                      className={`ml-2 inline-flex items-center gap-1 rounded-full px-2 py-0.5 font-mono text-[11px] ${
                        backendOnline ? "bg-green-500/10 text-green-600" : "bg-destructive/10 text-destructive"
                      }`}
                    >
                      <span className={`h-1.5 w-1.5 rounded-full ${backendOnline ? "bg-green-500" : "bg-destructive"}`} />
                      {backendOnline ? "AI ONLINE" : "AI OFFLINE"}
                    </span>
                  )}
                </div>
              </div>
              <div className="flex items-center gap-2">
                {isAdmin ? (
                  <>
                    <span className="inline-flex items-center gap-1 rounded-full bg-primary/10 px-2.5 py-0.5 text-xs font-medium text-primary">
                      <ShieldCheck className="h-3.5 w-3.5" />
                      Admin
                    </span>
                    <span className="hidden text-sm text-muted-foreground sm:inline">
                      {currentUser?.username}
                    </span>
                    <Button
                      variant="ghost"
                      size="icon"
                      onClick={handleLogout}
                      className="h-9 w-9 rounded-lg"
                      title="Sign out"
                      aria-label="Sign out"
                    >
                      <LogOut className="h-4 w-4" />
                    </Button>
                  </>
                ) : (
                  <Link
                    to="/admin-login"
                    className="inline-flex items-center gap-1 rounded-md px-2.5 py-1.5 text-xs font-medium text-muted-foreground hover:bg-accent/20 hover:text-foreground"
                  >
                    <ShieldCheck className="h-3.5 w-3.5" />
                    Admin Login
                  </Link>
                )}
                <Button
                  variant="ghost"
                  size="icon"
                  onClick={() => setTheme(theme === "dark" ? "light" : "dark")}
                  className="h-9 w-9 rounded-lg"
                >
                  <Sun className="h-4 w-4 rotate-0 scale-100 transition-all dark:-rotate-90 dark:scale-0" />
                  <Moon className="absolute h-4 w-4 rotate-90 scale-0 transition-all dark:rotate-0 dark:scale-100" />
                  <span className="sr-only">Toggle theme</span>
                </Button>
              </div>
            </div>
          </header>

          <div className="flex-1 overflow-y-auto">
            <div className="mx-auto max-w-4xl p-4 md:p-6">
              {isMapOpen && (
                <div className="mb-4">
                  <CampusMapPanel
                    onClose={() => {
                      setMapAction(null);
                      setIsMapOpen(false);
                    }}
                    isAdmin={isAdmin}
                    focusLocationId={mapAction?.location_id}
                    focusQuery={mapAction?.query}
                    routeStartId={mapAction?.start_id}
                    routeEndId={mapAction?.end_id}
                  />
                </div>
              )}
              <div className="rounded-2xl border border-border/60 bg-card/55 p-4 shadow-card backdrop-blur-sm md:p-6">
                <div className="space-y-4">
                  {messages.map((message) => {
                    if (message.type === "text") {
                      return (
                        <MessageBubble
                          key={message.id}
                          message={message.content || ""}
                          isUser={message.isUser}
                          externalLink={message.externalLink}
                        />
                      );
                    }
                    if (message.type === "map") {
                      return <MapPreviewCard key={message.id} />;
                    }
                    if (message.type === "faculty") {
                      if (message.faculty && message.faculty.length > 0) {
                        return (
                          <div key={message.id} className="flex justify-start">
                            <div className="w-full max-w-3xl rounded-2xl border border-border bg-chat-bot-bg p-4 shadow-card">
                              <p className="mb-3 text-sm font-medium text-foreground">
                                {message.content || `Faculty Directory (${message.faculty.length})`}
                              </p>
                              <div className="max-h-80 overflow-auto rounded-lg border border-border">
                                <table className="w-full text-left text-xs md:text-sm">
                                  <thead className="sticky top-0 bg-muted/90 backdrop-blur-sm">
                                    <tr className="border-b border-border">
                                      <th className="px-3 py-2 font-semibold">Name</th>
                                      <th className="px-3 py-2 font-semibold">Department</th>
                                      <th className="px-3 py-2 font-semibold">Designation</th>
                                      <th className="px-3 py-2 font-semibold">Email</th>
                                    </tr>
                                  </thead>
                                  <tbody className="divide-y divide-border/60">
                                    {message.faculty.map((member, idx) => (
                                      <tr key={`${member.name}-${idx}`} className="hover:bg-muted/30">
                                        <td className="px-3 py-2 font-medium">{member.name}</td>
                                        <td className="px-3 py-2 text-muted-foreground">{member.department}</td>
                                        <td className="px-3 py-2 text-muted-foreground">{member.designation}</td>
                                        <td className="px-3 py-2 font-mono text-xs">{member.email}</td>
                                      </tr>
                                    ))}
                                  </tbody>
                                </table>
                              </div>
                            </div>
                          </div>
                        );
                      }
                      return <FacultyCarousel key={message.id} />;
                    }
                    if (message.type === "placements") {
                      if (message.placements && message.placements.length > 0) {
                        return (
                          <div key={message.id} className="w-full max-w-4xl rounded-xl border bg-card p-4 shadow-sm">
                            <div className="mb-3 flex items-center justify-between">
                              <h3 className="text-sm font-semibold">
                                {message.content || `Placement Records (${message.placements.length})`}
                              </h3>
                            </div>
                            <div className="max-h-80 overflow-auto rounded-md border">
                              <table className="w-full text-left text-xs">
                                <thead className="sticky top-0 bg-muted">
                                  <tr>
                                    <th className="px-3 py-2 font-semibold">Year</th>
                                    <th className="px-3 py-2 font-semibold">Branch</th>
                                    <th className="px-3 py-2 font-semibold">Highest CTC (LPA)</th>
                                    <th className="px-3 py-2 font-semibold">Students Placed</th>
                                    <th className="px-3 py-2 font-semibold">Scope</th>
                                  </tr>
                                </thead>
                                <tbody className="divide-y">
                                  {message.placements.map((row, idx) => (
                                    <tr key={`${row.year}-${row.branch}-${idx}`} className="hover:bg-muted/50">
                                      <td className="px-3 py-2 font-medium">{row.year ?? "—"}</td>
                                      <td className="px-3 py-2">{row.branch}</td>
                                      <td className="px-3 py-2">{row.package_lpa !== null ? `${row.package_lpa} LPA` : "—"}</td>
                                      <td className="px-3 py-2">{row.students_placed ?? "—"}</td>
                                      <td className="px-3 py-2 text-muted-foreground">{row.company}</td>
                                    </tr>
                                  ))}
                                </tbody>
                              </table>
                            </div>
                          </div>
                        );
                      }
                      return <PlacementChart key={message.id} />;
                    }
                    if (message.type === "navigation" && message.navigation) {
                      return (
                        <NavigationCard
                          key={message.id}
                          title={message.content}
                          navigation={message.navigation}
                        />
                      );
                    }
                    if (message.type === "pdf" && message.servePdf) {
                      return (
                        <div key={message.id} className="flex justify-start">
                          <div className="flex max-w-sm flex-col gap-2">
                            <PdfAttachmentCard
                              filename={message.servePdf}
                              filepath={message.servePdfPath ?? ""}
                              caption={message.content}
                            />
                          </div>
                        </div>
                      );
                    }
                    return null;
                  })}
                  {isTyping && <TypingIndicator />}
                  <div ref={messagesEndRef} />
                </div>
              </div>
            </div>
          </div>

          <div className="sticky bottom-0 border-t border-border/70 bg-card/60 backdrop-blur-md">
            <div className="mx-auto max-w-4xl p-4">
              <ChatInput onSend={handleSendMessage} disabled={isTyping} />
            </div>
          </div>
        </div>
      </div>
    </SidebarProvider>
  );
};

export default Index;