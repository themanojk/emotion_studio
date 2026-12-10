import { createBrowserRouter } from "react-router";

import { Layout } from "./components/Layout";
import { DashboardPage } from "./features/dashboard/DashboardPage";
import { LibraryPage } from "./features/library/LibraryPage";
import { ClipReviewPage } from "./features/review/ClipReviewPage";
import { ReviewQueuePage } from "./features/review/ReviewQueuePage";
import { PlaceholderPage } from "./features/placeholder/PlaceholderPage";

export const router = createBrowserRouter([
  {
    element: <Layout />,
    children: [
      { index: true, element: <DashboardPage /> },
      { path: "library", element: <LibraryPage /> },
      { path: "review", element: <ReviewQueuePage /> },
      { path: "review/:clipId", element: <ClipReviewPage /> },
      { path: "clips", element: <PlaceholderPage title="Clips" milestone="Frontend v1" /> },
      { path: "speakers", element: <PlaceholderPage title="Speakers" milestone="Frontend v1" /> },
      { path: "exports", element: <PlaceholderPage title="Exports" milestone="the export step" /> },
    ],
  },
]);
