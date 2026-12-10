import { createBrowserRouter } from "react-router";

import { Layout } from "./components/Layout";
import { DashboardPage } from "./features/dashboard/DashboardPage";
import { ExportsPage } from "./features/exports/ExportsPage";
import { LibraryPage } from "./features/library/LibraryPage";
import { ReviewQueuePage } from "./features/review/ReviewQueuePage";
import { PlaceholderPage } from "./features/placeholder/PlaceholderPage";

export const router = createBrowserRouter([
  {
    element: <Layout />,
    children: [
      { index: true, element: <DashboardPage /> },
      { path: "library", element: <LibraryPage /> },
      {
        path: "library/:sourceId",
        lazy: async () => ({
          Component: (await import("./features/moments/MomentsPage")).MomentsPage,
        }),
      },
      { path: "review", element: <ReviewQueuePage /> },
      {
        // the clip page carries wavesurfer; load it when a clip is first opened
        path: "review/:clipId",
        lazy: async () => ({
          Component: (await import("./features/review/ClipReviewPage")).ClipReviewPage,
        }),
      },
      { path: "clips", element: <PlaceholderPage title="Clips" milestone="Frontend v1" /> },
      { path: "speakers", element: <PlaceholderPage title="Speakers" milestone="Frontend v1" /> },
      { path: "exports", element: <ExportsPage /> },
    ],
  },
]);
