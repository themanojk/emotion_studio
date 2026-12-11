import { createBrowserRouter } from "react-router";

import { Layout } from "./components/Layout";
import { ClipsPage } from "./features/clips/ClipsPage";
import { DashboardPage } from "./features/dashboard/DashboardPage";
import { ExportsPage } from "./features/exports/ExportsPage";
import { LibraryPage } from "./features/library/LibraryPage";
import { ReviewQueuePage } from "./features/review/ReviewQueuePage";
import { SpeakersPage } from "./features/speakers/SpeakersPage";
import { RemoteJobsPage } from "./features/remote/RemoteJobsPage";

import { TrainingPage } from "./features/remote/TrainingPage";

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
        path: "review/listen",
        lazy: async () => ({
          Component: (await import("./features/review/ListenThroughPage")).ListenThroughPage,
        }),
      },
      {
        // the clip page carries wavesurfer; load it when a clip is first opened
        path: "review/:clipId",
        lazy: async () => ({
          Component: (await import("./features/review/ClipReviewPage")).ClipReviewPage,
        }),
      },
      { path: "clips", element: <ClipsPage /> },
      { path: "speakers", element: <SpeakersPage /> },
      { path: "exports", element: <ExportsPage /> },
      { path: "remote-processing", element: <RemoteJobsPage /> },
      { path: "training", element: <TrainingPage /> },
    ],
  },
]);
