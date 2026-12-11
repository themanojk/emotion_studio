import { Fragment } from "react";
import { Link, useLocation } from "react-router";

import {
  Breadcrumb,
  BreadcrumbItem,
  BreadcrumbLink,
  BreadcrumbList,
  BreadcrumbPage,
  BreadcrumbSeparator,
} from "@/components/ui/breadcrumb";

const NAMES: Record<string, string> = {
  library: "Library",
  review: "Review",
  clips: "Clips",
  speakers: "Speakers",
  exports: "Exports",
  "remote-processing": "Remote processing",
  training: "Training",
};

/** Where the current page sits: Studio › Review › Clip 7. */
export function AppBreadcrumb() {
  const { pathname, search } = useLocation();
  const parts = pathname.split("/").filter(Boolean);
  const crumbs = [
    { to: "/", name: "Studio" },
    ...parts.map((p, i) => ({
      to: `/${parts.slice(0, i + 1).join("/")}${i === 0 && parts[0] === "review" ? search : ""}`,
      name:
        NAMES[p] ??
        (parts[0] === "review" ? `Clip ${p}` : parts[0] === "library" ? `Recording ${p}` : p),
    })),
  ];
  if (parts.length === 0) crumbs.push({ to: "/", name: "Dashboard" });
  return (
    <Breadcrumb>
      <BreadcrumbList>
        {crumbs.map((c, i) => (
          <Fragment key={`${c.to}-${i}`}>
            {i > 0 && <BreadcrumbSeparator />}
            <BreadcrumbItem>
              {i === crumbs.length - 1 ? (
                <BreadcrumbPage>{c.name}</BreadcrumbPage>
              ) : (
                <BreadcrumbLink asChild>
                  <Link to={c.to}>{c.name}</Link>
                </BreadcrumbLink>
              )}
            </BreadcrumbItem>
          </Fragment>
        ))}
      </BreadcrumbList>
    </Breadcrumb>
  );
}
