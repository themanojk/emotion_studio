import {
  AudioLinesIcon,
  BrainCircuitIcon,
  DownloadIcon,
  FolderOpenIcon,
  LayoutDashboardIcon,
  ListChecksIcon,
  UsersIcon,
  type LucideIcon,
} from "lucide-react";
import { NavLink, useLocation } from "react-router";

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

type Item = { to: string; label: string; icon: LucideIcon };

const WORK: Item[] = [
  { to: "/", label: "Dashboard", icon: LayoutDashboardIcon },
  { to: "/library", label: "Library", icon: FolderOpenIcon },
  { to: "/review", label: "Review", icon: ListChecksIcon },
  { to: "/clips", label: "Clips", icon: AudioLinesIcon },
  { to: "/speakers", label: "Speakers", icon: UsersIcon },
  { to: "/exports", label: "Exports", icon: DownloadIcon },
  { to: "/remote-processing", label: "Remote processing", icon: AudioLinesIcon },
  { to: "/training", label: "Training", icon: BrainCircuitIcon },
];

function isActive(path: string, to: string): boolean {
  return to === "/" ? path === "/" : path === to || path.startsWith(`${to}/`);
}

/** The app's navigation: name and mark, and the pages in the order the work flows. */
export function AppSidebar() {
  const { pathname } = useLocation();
  const render = (items: Item[]) =>
    items.map((item) => (
      <SidebarMenuItem key={item.to}>
        <SidebarMenuButton asChild isActive={isActive(pathname, item.to)} tooltip={item.label}>
          <NavLink to={item.to} end={item.to === "/"}>
            <item.icon aria-hidden />
            <span>{item.label}</span>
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
      </SidebarContent>
      <SidebarFooter>
        <p className="px-2 text-[11px] text-muted-foreground group-data-[collapsible=icon]:hidden">
          Local studio · aayam-expressive-1.0
        </p>
      </SidebarFooter>
    </Sidebar>
  );
}
