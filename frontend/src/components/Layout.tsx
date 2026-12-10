import { Outlet } from "react-router";

import { Separator } from "@/components/ui/separator";
import { SidebarInset, SidebarProvider, SidebarTrigger } from "@/components/ui/sidebar";
import { Toaster } from "@/components/ui/sonner";
import { TooltipProvider } from "@/components/ui/tooltip";

import { AppBreadcrumb } from "./AppBreadcrumb";
import { AppSidebar } from "./AppSidebar";
import { ReviewerPicker } from "./ReviewerPicker";
import { ThemeToggle } from "./ThemeToggle";

/** The app shell: sidebar navigation, a top bar, and the page. */
export function Layout() {
  return (
    <TooltipProvider delayDuration={300}>
      <SidebarProvider>
        <AppSidebar />
        {/* min-w-0: a wide table scrolls inside its card instead of widening the whole page
            (which pushed its right-hand buttons off screen) */}
        <SidebarInset className="min-w-0">
          <header className="sticky top-0 z-20 flex h-14 shrink-0 items-center gap-2 border-b bg-background/85 px-4 backdrop-blur">
            <SidebarTrigger className="-ml-1" />
            <Separator orientation="vertical" className="mr-1 data-[orientation=vertical]:h-4" />
            <AppBreadcrumb />
            <div className="ml-auto flex items-center gap-2">
              <ReviewerPicker />
              <ThemeToggle />
            </div>
          </header>
          <main className="mx-auto w-full min-w-0 max-w-[1400px] flex-1 px-4 py-6 md:px-8 md:py-8">
            <Outlet />
          </main>
        </SidebarInset>
        <Toaster position="bottom-right" richColors closeButton />
      </SidebarProvider>
    </TooltipProvider>
  );
}
