import { NavLink, Outlet } from "react-router";

import { ReviewerPicker } from "./ReviewerPicker";

const NAV = [
  { to: "/", label: "Dashboard" },
  { to: "/library", label: "Library" },
  { to: "/review", label: "Review" },
  { to: "/clips", label: "Clips" },
  { to: "/speakers", label: "Speakers" },
  { to: "/exports", label: "Exports" },
];

export function Layout() {
  return (
    <div className="min-h-screen bg-neutral-50 text-neutral-900">
      <header className="border-b border-neutral-200 bg-white">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-x-8 gap-y-2 px-6 py-3">
          <span className="font-semibold">Emotion Clip Studio</span>
          <nav aria-label="Main" className="flex gap-1">
            {NAV.map((item) => (
              <NavLink
                key={item.to}
                to={item.to}
                end={item.to === "/"}
                className={({ isActive }) =>
                  `rounded px-3 py-1.5 text-sm ${isActive ? "bg-neutral-900 text-white" : "hover:bg-neutral-100"}`
                }
              >
                {item.label}
              </NavLink>
            ))}
          </nav>
          <ReviewerPicker />
        </div>
      </header>
      <main className="mx-auto max-w-6xl px-6 py-8">
        <Outlet />
      </main>
    </div>
  );
}
