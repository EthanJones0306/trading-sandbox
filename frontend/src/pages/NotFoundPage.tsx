import { Link } from "react-router-dom";
import { EmptyState } from "../components/States";

export function NotFoundPage() {
  return (
    <EmptyState title="Page not found">
      <p>There is nothing at this address. <Link to="/">Back to all runs</Link>.</p>
    </EmptyState>
  );
}
