import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Route, Routes } from "react-router-dom";

import { Layout } from "./components/Layout";
import { RepositoryPage } from "./pages/RepositoryPage";
import { RepositoryPicker } from "./pages/RepositoryPicker";
import "./styles.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <BrowserRouter>
      <Routes>
        <Route element={<Layout />}>
          <Route index element={<RepositoryPicker />} />
          <Route path="repos/:owner/:name" element={<RepositoryPage />} />
        </Route>
      </Routes>
    </BrowserRouter>
  </StrictMode>,
);
