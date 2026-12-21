import { Link, Outlet } from "react-router-dom";

import { BackendStatus } from "./BackendStatus";

// The frame every page shares: a header with the backend status, and the page below it.
export function Layout() {
  return (
    <div className="layout">
      <header className="header">
        <Link to="/" className="title">
          Agent PR Forecasting
        </Link>
        <BackendStatus />
      </header>
      <main className="page">
        <Outlet />
      </main>
    </div>
  );
}
