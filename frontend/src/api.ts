export type Source = "demo" | "existing";
export type Status = "scanning" | "import" | "working" | "failed" | "review" | "results";
export type Action = "preview" | "retry" | "confirm" | "review" | "back_to_import" | "discard";
export type Notice = { code: string; message: string };
export type Run = {
  id: string;
  year: number;
  source: Source;
  status: Status;
  actions: Action[];
  recognized: string[];
  ignored: { file: string; reason: string }[];
  error: Notice | null;
};
export type Reference = { file: string; sheet: string | null; rows: number[] };
export type Row = {
  date: string;
  type: "BUY" | "VEST" | "EXERCISE" | "SELL";
  shares: string;
  price_eur: string;
  source: Reference | null;
  confirmation: Reference | null;
  warnings: string[];
  fx_pending: boolean;
};
export type Report = {
  symbol: string | null;
  date_range: [string, string];
  excluded: number;
  fx_pending: boolean;
  opening_shares: string;
  opening_average_eur: string;
  gains: string;
  losses: string;
  net: string;
  display: { gains: string; losses: string; net: string };
  earlier: Row[];
  transactions: Row[];
};
export type Settings = { demo_year: number; default_year: number; current_year: number; run: Run | null };

export async function request<T>(path: string, data?: object): Promise<T> {
  const response = await fetch(`/api${path}`, data === undefined ? undefined : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
  });
  if (!response.ok) {
    if (response.status === 401) throw new Error("Open the wizard again from the tax-ui launcher.");
    const error = await response.json().catch(() => null);
    throw new Error(error?.message ?? "The local wizard could not complete this request.");
  }
  return response.status === 204 ? (undefined as T) : response.json();
}

export async function connect(): Promise<Settings> {
  const token = new URLSearchParams(location.hash.slice(1)).get("token");
  if (token) {
    history.replaceState(null, "", location.pathname);
    await request<void>("/bootstrap", { token });
  }
  return request<Settings>("/wizard");
}
