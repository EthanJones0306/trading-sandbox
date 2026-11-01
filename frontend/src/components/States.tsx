import { CircleAlert, FolderOpen, RotateCw } from "lucide-react";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { ApiError } from "../api";

export function Loading({ what }: { what: string }) {
  return (
    <div className="card skeleton" role="status" aria-live="polite">
      <span className="spinner" aria-hidden="true" />
      Loading {what}…
    </div>
  );
}

export function ErrorState({ error, onRetry }: { error: Error; onRetry?: () => void }) {
  const unreachable = error instanceof ApiError && error.unreachable;
  const notFound = error instanceof ApiError && error.status === 404;
  return (
    <div className="card state error" role="alert">
      <span className="state-icon"><CircleAlert size={20} aria-hidden="true" /></span>
      <h2>{unreachable ? "Can't reach the sandbox API" : notFound ? "Not found" : "Something went wrong"}</h2>
      {unreachable ? (
        <p>
          Start the API from the project root with <code>python -m sandbox serve</code> (it listens on
          127.0.0.1:8765), then try again.
        </p>
      ) : (
        <p>{error.message}</p>
      )}
      {notFound && <Link to="/">Back to all runs</Link>}
      {onRetry && !notFound && (
        <button type="button" className="btn" onClick={onRetry}>
          <RotateCw size={14} aria-hidden="true" /> Try again
        </button>
      )}
    </div>
  );
}

export function EmptyState({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="card state">
      <span className="state-icon"><FolderOpen size={20} aria-hidden="true" /></span>
      <h2>{title}</h2>
      {children}
    </div>
  );
}
