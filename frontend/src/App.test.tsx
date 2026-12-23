import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";
import type { Report, Run } from "./api";

const scrollTo = vi.fn();
beforeEach(() => {
  scrollTo.mockClear();
  vi.stubGlobal("scrollTo", scrollTo);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  history.replaceState(null, "", "/");
});

const demo: Run = {
  id: "demo-run", year: 2021, source: "demo", status: "import", actions: ["preview", "discard"],
  recognized: [], ignored: [], error: null,
};
const report: Report = {
  symbol: "DEMO", date_range: ["2020-11-27", "2021-11-15"], excluded: 1, fx_pending: false,
  opening_shares: "20", opening_average_eur: "40.0000", gains: "165.20", losses: "-36.00",
  net: "129.20", display: { gains: "165.20", losses: "-36.00", net: "129.20" },
  filing: { gains: "165,20", losses: "-36,00" }, missing_confirmations: [],
  earlier: [], transactions: [{
    id: 1, date: "2021-02-15", type: "SELL", shares: "4.5", price_eur: "32.0000",
    price_usd: "40", rate: "0.8", proceeds_eur: "144.0000", average_before: "40.0000",
    realized: "-36.0000", acquisitions: [],
    source: { file: "orders/orders.xlsx", sheet: "Orders", rows: [3] },
    confirmation: null, warnings: [], evidence_number: "", fx_pending: false,
  }],
};

function response(data: object | null, status = 200) {
  return new Response(data === null ? null : JSON.stringify(data), { status });
}

test("uses the 2021 demo, reviews source references and confirms the exact result", async () => {
  history.replaceState(null, "", "/#token=one-time-test");
  const fetchMock = vi.fn(async (path: string, init?: RequestInit) => {
    if (path.endsWith("/bootstrap")) return response(null, 204);
    if (path.endsWith("/wizard")) return response({ demo_year: 2021, default_year: 2025, current_year: 2026, run: null });
    if (path.endsWith("/runs")) return response(demo);
    if (path.endsWith("/report")) return response(report);
    const { action } = JSON.parse(String(init?.body));
    return action === "preview"
      ? response({ ...demo, status: "review", actions: ["confirm", "back_to_import", "discard"] })
      : response({ ...demo, status: "results", actions: ["review", "discard"] });
  });
  vi.stubGlobal("fetch", fetchMock);

  render(<App />);
  expect(await screen.findByDisplayValue("2025")).toBeTruthy();
  expect(location.hash).toBe("");
  scrollTo.mockClear();
  fireEvent.click(screen.getByRole("button", { name: "Try the demo" }));
  expect(await screen.findByText("Synthetic records · not for filing")).toBeTruthy();
  await waitFor(() => expect(scrollTo).toHaveBeenCalledWith(0, 0));
  expect(fetchMock).toHaveBeenCalledWith("/api/runs", expect.objectContaining({
    body: JSON.stringify({ source: "demo" }),
  }));
  scrollTo.mockClear();
  fireEvent.click(screen.getByRole("button", { name: "Calculate preview" }));
  expect(await screen.findByText("40.0000")).toBeTruthy();
  await waitFor(() => expect(scrollTo).toHaveBeenCalledWith(0, 0));
  expect(screen.queryByText("Security")).toBeNull();
  expect(screen.getByText(/0 means you held none before this year/)).toBeTruthy();
  expect(screen.getByText("27.11.2020")).toBeTruthy();
  expect(screen.getByText("15.11.2021")).toBeTruthy();
  fireEvent.click(screen.getByText("Sales"));
  expect(screen.getByText("orders/orders.xlsx · Orders · rows 3")).toBeTruthy();
  expect(screen.getByText("15.02.2021")).toBeTruthy();
  scrollTo.mockClear();
  fireEvent.click(screen.getByRole("button", { name: "Confirm review" }));
  expect(await screen.findByText("129.20 EUR")).toBeTruthy();
  await waitFor(() => expect(scrollTo).toHaveBeenCalledWith(0, 0));
  expect(screen.getByDisplayValue("-36,00")).toBeTruthy();
});

test("resumes an existing-file import on refresh without starting another job", async () => {
  const existing = {
    ...demo, source: "existing", year: 2025, recognized: ["orders/orders.xlsx"],
    ignored: [{ file: "notes.txt", reason: "Not a supported broker export." }],
  };
  const fetchMock = vi.fn(async () => response({ demo_year: 2021, default_year: 2025, current_year: 2026, run: existing }));
  vi.stubGlobal("fetch", fetchMock);
  render(<App />);
  expect(await screen.findByText("orders/orders.xlsx")).toBeTruthy();
  expect(screen.getByText("Not a supported broker export.")).toBeTruthy();
  expect(fetchMock).toHaveBeenCalledExactlyOnceWith("/api/wizard", undefined);
});

test("shows provisional rows in Results and sends Recalculate through preview", async () => {
  const results = { ...demo, source: "existing", status: "results", actions: ["preview", "review", "discard", "export"] };
  const warning = "The ECB has not yet published the exchange rate for this date. This amount is provisional.";
  const provisionalReport = { ...report, fx_pending: true,
    transactions: [{ ...report.transactions[0], fx_pending: true, warnings: [warning] }] };
  const fetchMock = vi.fn(async (path: string) => {
    if (path.endsWith("/wizard")) return response({ demo_year: 2021, default_year: 2025, current_year: 2026, run: results });
    if (path.endsWith("/report")) return response(provisionalReport);
    return response({ ...results, status: "review", actions: ["confirm", "back_to_import", "discard"] });
  });
  vi.stubGlobal("fetch", fetchMock);
  render(<App />);
  expect((await screen.findByRole("note")).textContent).toMatch(/some amounts are provisional/i);
  expect(within(screen.getByRole("table", { name: "Sales" })).getByText(warning)).toBeTruthy();
  expect(screen.getByRole("button", { name: "Prepare exports" })).toBeTruthy();
  expect(fetchMock.mock.calls.map(([path]) => path)).toEqual(["/api/wizard", "/api/runs/demo-run/report"]);
  fireEvent.click(screen.getByRole("button", { name: "Recalculate" }));
  expect(await screen.findByRole("button", { name: "Confirm review" })).toBeTruthy();
  expect(fetchMock).toHaveBeenCalledWith("/api/runs/demo-run/actions", expect.objectContaining({
    body: JSON.stringify({ action: "preview" }),
  }));
});

test("highlights and opens transactions with a file or stock warning", async () => {
  const review = { ...demo, status: "review" };
  const warnings = ["The stock name or ticker is not recorded.", "The E-Trade file orders/orders.xlsx is missing."];
  const fetchMock = vi.fn(async (path: string) => response(path.endsWith("/wizard")
    ? { demo_year: 2021, default_year: 2025, current_year: 2026, run: review }
    : { ...report, transactions: [{ ...report.transactions[0], warnings }] }));
  vi.stubGlobal("fetch", fetchMock);
  render(<App />);
  const row = (await screen.findByText(warnings[0])).closest("tr");
  expect(row?.classList.contains("warning-row")).toBe(true);
  expect(row?.textContent).toContain(warnings[1]);
  expect(row?.textContent).toContain("orders/orders.xlsx · Orders · rows 3");
  expect(row?.closest("details")?.open).toBe(true);
});

test("allows the current year and labels it as provisional on Year and Results", async () => {
  const fetchMock = vi.fn(async (path: string) => {
    if (path.endsWith("/wizard")) return response({ demo_year: 2021, default_year: 2025, current_year: 2026, run: null });
    if (path.endsWith("/runs")) return response({ ...demo, source: "existing", year: 2026, status: "results" });
    return response(report);
  });
  vi.stubGlobal("fetch", fetchMock);
  render(<App />);
  const input = await screen.findByRole("spinbutton");
  expect(input.getAttribute("max")).toBe("2026");
  fireEvent.change(input, { target: { value: "2026" } });
  expect(screen.getByRole("note").textContent).toContain("only covers transactions to date");
  fireEvent.click(screen.getByRole("button", { name: "Use existing files" }));
  expect(await screen.findByRole("heading", { name: "Capital gains and losses" })).toBeTruthy();
  expect(screen.getByText("Provisional").parentElement?.textContent).toContain("only covers transactions to date");
  expect(fetchMock).toHaveBeenCalledWith("/api/runs", expect.objectContaining({
    body: JSON.stringify({ source: "existing", year: 2026 }),
  }));
});
