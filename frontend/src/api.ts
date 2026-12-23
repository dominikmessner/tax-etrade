export type Source = "demo" | "existing" | "manual" | "etrade";
export type Status = "scanning" | "import" | "working" | "failed" | "review" | "results" | "login" | "downloading" | "uploading" | "exporting";
export type Action = "preview" | "retry" | "confirm" | "review" | "back_to_import" | "discard" | "login" | "use_saved" | "cancel" | "export" | "retry_export";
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
  progress?: { step: string; state: string; done: number | null; total: number | null }[];
  saved_session?: boolean;
  export?: { location: string | null; complete: boolean; artifacts: string[]; warnings: string[]; failed: boolean };
};
export type Reference = { file: string; sheet: string | null; rows: number[] };
export type Row = {
  id: number;
  date: string;
  type: "BUY" | "VEST" | "EXERCISE" | "SELL";
  shares: string;
  price_eur: string;
  price_usd: string;
  rate: string;
  proceeds_eur: string;
  average_before: string;
  realized: string;
  acquisitions: number[];
  source: Reference | null;
  confirmation: Reference | null;
  warnings: string[];
  fx_pending: boolean;
  evidence_number: string;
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
  filing: { gains: string; losses: string };
  missing_confirmations: { type: Row["type"]; date: string }[];
  earlier: Row[];
  transactions: Row[];
};
export type Settings = { demo_year: number; default_year: number; current_year: number; run: Run | null; saved_session: boolean };

async function readResponse<T>(response: Response): Promise<T> {
  if (!response.ok) {
    if (response.status === 401) throw new Error("Open the wizard again from the tax-ui launcher.");
    const error = await response.json().catch(() => null);
    throw new Error(error?.message ?? "The local wizard could not complete this request.");
  }
  return response.status === 204 ? (undefined as T) : response.json();
}

export async function request<T>(path: string, data?: object, method = "POST"): Promise<T> {
  return readResponse<T>(await fetch(`/api${path}`, data === undefined ? undefined : {
    method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
  }));
}

export async function upload(id: string, file: File): Promise<Run> {
  return readResponse<Run>(await fetch(`/api/runs/${id}/files`, {
    method: "POST", headers: { "X-Tax-Filename": encodeURIComponent(file.name) }, body: file,
  }));
}

export async function connect(): Promise<Settings> {
  const token = new URLSearchParams(location.hash.slice(1)).get("token");
  if (token) {
    history.replaceState(null, "", location.pathname);
    await request<void>("/bootstrap", { token });
  }
  return request<Settings>("/wizard");
}
