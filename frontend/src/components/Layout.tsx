import { Moon, Sun, TrendingUp } from "lucide-react";
import { Link, NavLink, Outlet } from "react-router-dom";
import { useTheme } from "../hooks/useTheme";

export function Layout() {
  const { theme, toggle } = useTheme();
  const next = theme === "dark" ? "light" : "dark";
  return (
    <>
      <header className="topbar">
        <div className="container topbar-inner">
          <Link to="/" className="brand">
            <span className="brand-mark"><TrendingUp size={16} aria-hidden="true" /></span>
            <span>Trading sandbox <span className="brand-sub">paper</span></span>
          </Link>
          <nav className="topnav" aria-label="Main">
            <NavLink to="/" end>Overview</NavLink>
            <NavLink to="/research">Research</NavLink>
            <NavLink to="/polymarket">Polymarket</NavLink>
            <NavLink to="/my-trades">Ethan&apos;s trades</NavLink>
          </nav>
          <button type="button" className="btn btn-icon btn-ghost" onClick={toggle} aria-label={`Switch to ${next} theme`} title={`Switch to ${next} theme`}>
            {theme === "dark" ? <Sun size={18} aria-hidden="true" /> : <Moon size={18} aria-hidden="true" />}
          </button>
        </div>
      </header>
      <main className="container">
        <Outlet />
      </main>
      <footer className="container site-foot">
        Paper trading only: fake money on real market prices. Nothing here is financial advice, and past results,
        simulated or live, don&apos;t predict future ones.
      </footer>
    </>
  );
}
