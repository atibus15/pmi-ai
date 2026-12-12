// --------------------------------------------------------------------------------------------
// FILE DEFINITION  (admin-frontend/src/main.tsx)
//   Purpose   : React entry point mounting the router and App.
//   Data flow : DF-8
//   Input     : -
//   Output    : DOM
//   Used by   : index.html
//   See docs/data-flow.md for the diagrams of each flow.
// --------------------------------------------------------------------------------------------
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import App from "./App";
import "./index.css";
import { PageErrorBoundary } from "./ui";

// Last-resort boundary: anything that escapes the per-page boundary shows a message, not a blank page.
createRoot(document.getElementById("root")!, {
  onUncaughtError: (error, info) => console.error("Uncaught React error", error, info.componentStack),
}).render(
  <StrictMode>
    <PageErrorBoundary fullPage>
      <BrowserRouter>
        <App />
      </BrowserRouter>
    </PageErrorBoundary>
  </StrictMode>,
);
