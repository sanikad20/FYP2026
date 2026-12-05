import { Bot, MapPin, Users, GraduationCap, MessageSquare, ShieldCheck, LogOut } from "lucide-react";
import { Link } from "react-router-dom";
import {
  Sidebar,
  SidebarContent,
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  useSidebar,
} from "@/components/ui/sidebar";

interface AppSidebarProps {
  onChatSelect?: () => void;
  onCampusMapToggle?: () => void;
  onFacultySelect?: () => void;
  onPlacementsSelect?: () => void;
  isAdmin?: boolean;
  onLogout?: () => void;
}

export function AppSidebar({
  onChatSelect,
  onCampusMapToggle,
  onFacultySelect,
  onPlacementsSelect,
  isAdmin = false,
  onLogout,
}: AppSidebarProps) {
  const { state } = useSidebar();
  const isCollapsed = state === "collapsed";

  const quickActions = [
    { title: "Chat Assistant", icon: MessageSquare, onClick: onChatSelect },
    { title: "Campus Map", icon: MapPin, onClick: onCampusMapToggle },
    { title: "Faculty Info", icon: Users, onClick: onFacultySelect },
    { title: "Placements", icon: GraduationCap, onClick: onPlacementsSelect },
  ];

  return (
    <Sidebar
      collapsible="icon"
      className={isCollapsed ? "w-16" : "w-64"}
    >
      <SidebarContent>
        <SidebarGroup>
          <SidebarGroupLabel className="flex items-center gap-2 px-4 py-4">
            <Bot className="h-5 w-5" />
            {!isCollapsed && <span className="font-semibold">Smart Campus</span>}
          </SidebarGroupLabel>
          <SidebarGroupContent>
            <SidebarMenu>
              {quickActions.map((item) => (
                <SidebarMenuItem key={item.title}>
                  <SidebarMenuButton
                    className="hover:bg-accent/10"
                    onClick={() => {
                      if (item.onClick) {
                        item.onClick();
                      }
                    }}
                  >
                    <item.icon className="h-4 w-4" />
                    {!isCollapsed && <span>{item.title}</span>}
                  </SidebarMenuButton>
                </SidebarMenuItem>
              ))}
            </SidebarMenu>
          </SidebarGroupContent>
        </SidebarGroup>

        <SidebarGroup className="mt-auto">
          <SidebarGroupContent>
            <SidebarMenu>
              {isAdmin ? (
                <SidebarMenuItem>
                  <SidebarMenuButton
                    className="hover:bg-accent/10 text-muted-foreground"
                    onClick={onLogout}
                  >
                    <LogOut className="h-4 w-4" />
                    {!isCollapsed && <span>Sign Out (Admin)</span>}
                  </SidebarMenuButton>
                </SidebarMenuItem>
              ) : (
                <SidebarMenuItem>
                  <SidebarMenuButton asChild className="hover:bg-accent/10 text-muted-foreground">
                    <Link to="/admin-login">
                      <ShieldCheck className="h-4 w-4" />
                      {!isCollapsed && <span>Admin Login</span>}
                    </Link>
                  </SidebarMenuButton>
                </SidebarMenuItem>
              )}
            </SidebarMenu>
          </SidebarGroupContent>
        </SidebarGroup>
      </SidebarContent>
    </Sidebar>
  );
}
