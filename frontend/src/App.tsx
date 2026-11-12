import { BrowserRouter, Route, Routes } from "react-router-dom";
import { Layout } from "./components/Layout";
import { AgentPage } from "./pages/AgentPage";
import { NotFoundPage } from "./pages/NotFoundPage";
import { RunPage } from "./pages/RunPage";
import { MyTradesPage } from "./pages/MyTradesPage";
import { PolymarketPage } from "./pages/PolymarketPage";
import { ResearchPage } from "./pages/ResearchPage";
import { RunsPage } from "./pages/RunsPage";

export function App() {
  return (
    <BrowserRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      <Routes>
        <Route element={<Layout />}>
          <Route index element={<RunsPage />} />
          <Route path="runs/:id" element={<RunPage />} />
          <Route path="runs/:id/agents/:index" element={<AgentPage />} />
          <Route path="research" element={<ResearchPage />} />
          <Route path="polymarket" element={<PolymarketPage />} />
          <Route path="my-trades" element={<MyTradesPage />} />
          <Route path="*" element={<NotFoundPage />} />
        </Route>
      </Routes>
    </BrowserRouter>
  );
}
