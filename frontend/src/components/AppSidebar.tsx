import {
  AudioLinesIcon,
  DownloadIcon,
  FolderOpenIcon,
  LayoutDashboardIcon,
  ListChecksIcon,
  UsersIcon,
  type LucideIcon,
} from "lucide-react";
import { NavLink, useLocation } from "react-router";

import { Badge } from "@/components/ui/badge";
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarHeader,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
} from "@/components/ui/sidebar";

import { Logo } from "./Logo";

type Item = { to: string; label: string; icon: LucideIcon; soon?: boolean };

const WORK: Item[] = [
  { to: "/", label: "Dashboard", icon: LayoutDashboardIcon },
  { to: "/review", label: "Review", icon: ListChecksIcon },
  { to: "/library", label: "Library", icon: FolderOpenIcon },
];
const LATER: Item[] = [
  { to: "/clips", label: "Clips", icon: AudioLinesIcon, soon: true },
  { to: "/speakers", label: "Speakers", icon: UsersIcon, soon: true },
  { to: "/exports", label: "Exports", icon: DownloadIcon, soon: true },
];

function isActive(path: string, to: string): boolean {
  return to === "/" ? path === "/" : path === to || path.startsWith(`${to}/`);
}

/** The app's navigation: name and mark, the working pages, and the ones still to come. */
export function AppSidebar() {
  const { pathname } = useLocation();
  const render = (items: Item[]) =>
    items.map((item) => (
      <SidebarMenuItem key={item.to}>
        <SidebarMenuButton
          asChild
          isActive={isActive(pathname, item.to)}
          tooltip={item.label}
          className={item.soon ? "text-sidebar-foreground/55" : undefined}
        >
          <NavLink to={item.to} end={item.to === "/"}>
            <item.icon aria-hidden />
            <span>{item.label}</span>
            {item.soon && (
              <Badge variant="outline" className="ml-auto h-4 px-1.5 text-[10px] font-normal">
                soon
              </Badge>
            )}
          </NavLink>
        </SidebarMenuButton>
      </SidebarMenuItem>
    ));

  return (
    <Sidebar collapsible="icon" aria-label="Main">
      <SidebarHeader>
        <div className="flex items-center gap-2.5 px-1 py-1.5 group-data-[collapsible=icon]:px-0">
          <Logo />
          <div className="grid leading-tight group-data-[collapsible=icon]:hidden">
            <span className="text-sm font-semibold">Emotion Clip Studio</span>
            <span className="text-xs text-muted-foreground">Laughter dataset</span>
          </div>
        </div>
      </SidebarHeader>
      <SidebarContent>
        <SidebarGroup>
          <SidebarGroupLabel>Workspace</SidebarGroupLabel>
          <SidebarGroupContent>
            <SidebarMenu>{render(WORK)}</SidebarMenu>
          </SidebarGroupContent>
        </SidebarGroup>
        <SidebarGroup>
          <SidebarGroupLabel>Coming next</SidebarGroupLabel>
          <SidebarGroupContent>
            <SidebarMenu>{render(LATER)}</SidebarMenu>
          </SidebarGroupContent>
        </SidebarGroup>
      </SidebarContent>
      <SidebarFooter>
        <p className="px-2 text-[11px] text-muted-foreground group-data-[collapsible=icon]:hidden">
          Local studio · aayam-expressive-1.0
        </p>
      </SidebarFooter>
    </Sidebar>
  );
}
