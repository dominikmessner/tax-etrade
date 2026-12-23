import { useEffect, useState } from "react";
import { connect, request, upload } from "./api";
import type { Action, Reference, Report, Row, Run, Settings, Source } from "./api";
import { formatDate } from "./dates";

const steps = ["Year", "Import", "Review", "Results"] as const;
const types = { BUY: "Purchases", VEST: "RSU releases", EXERCISE: "Option exercises", SELL: "Sales" };

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "The local wizard could not complete this request.";
}

function referenceText(ref: Reference): string {
  return [ref.file, ref.sheet, ref.rows.length ? `rows ${ref.rows.join(", ")}` : ""]
    .filter(Boolean).join(" · ");
}

function TransactionGroup({ label, rows }: { label: string; rows: Row[] }) {
  const flagged = rows.filter((row) => row.warnings.length).length;
  const [open, setOpen] = useState(flagged > 0);
  return <details open={open} onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary>{label} <span className="count">{rows.length}</span>
      {flagged > 0 && <small className="warning-label">{flagged} to check</small>}
    </summary>
    <table aria-label={label}>
      <thead><tr><th>Date</th><th className="num">Shares</th><th className="num">EUR / share</th><th>E-Trade file</th></tr></thead>
      <tbody>{rows.map((row, index) => <tr key={index} className={row.warnings.length ? "warning-row" : undefined}>
        <td><span>Date</span><time dateTime={row.date}>{formatDate(row.date)}</time></td>
        <td className="num"><span>Shares</span>{row.shares}</td>
        <td className="num"><span>EUR / share</span>{row.price_eur}</td>
        <td><span>E-Trade file</span>{row.source ? referenceText(row.source) : "No file linked"}
          {row.confirmation && <small>Confirmation: {referenceText(row.confirmation)}</small>}
          {row.warnings.map((message) => <small className="row-warning" key={message}>
            <b>Check:</b> {message}
          </small>)}
        </td>
      </tr>)}</tbody>
    </table>
  </details>;
}

function Transactions({ title, rows }: { title: string; rows: Row[] }) {
  return <section className="transaction-section">
    <h3>{title}</h3>
    {rows.length === 0 && <p>None.</p>}
    {Object.entries(types).map(([type, label]) => {
      const group = rows.filter((row) => row.type === type);
      if (!group.length) return null;
      return <TransactionGroup key={type} label={label} rows={group} />;
    })}
  </section>;
}

export function App() {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [year, setYear] = useState("");
  const [run, setRun] = useState<Run | null>(null);
  const [preview, setPreview] = useState<{ id: string; report: Report } | null>(null);
  const [problem, setProblem] = useState("");
  const [pending, setPending] = useState(false);
  const [closed, setClosed] = useState(false);
  const inProgress = run ? ["working", "scanning", "login", "downloading", "uploading"].includes(run.status) : false;
  const canReview = run?.status === "review" || run?.status === "results";
  const report = preview?.id === run?.id ? preview?.report : null;
  const runId = run?.id;

  useEffect(() => {
    let active = true;
    connect().then((state) => {
      if (!active) return;
      setSettings(state);
      setRun(state.run);
      setYear(String(state.run?.year ?? state.default_year));
    }).catch((err: unknown) => { if (active) setProblem(errorMessage(err)); });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    if (!runId || !inProgress) return;
    const events = new EventSource(`/api/runs/${runId}/events`);
    events.onmessage = (event) => setRun(JSON.parse(event.data) as Run);
    events.onerror = () => {
      request<Run>(`/runs/${runId}`).then(setRun).catch((err: unknown) => {
        events.close();
        setProblem(errorMessage(err));
      });
    };
    return () => events.close();
  }, [runId, inProgress]);

  useEffect(() => {
    if (!runId || !canReview) return;
    let active = true;
    request<Report>(`/runs/${runId}/report`).then((data) => {
      if (active) setPreview({ id: runId, report: data });
    }).catch((err: unknown) => { if (active) setProblem(errorMessage(err)); });
    return () => { active = false; };
  }, [runId, canReview, run?.status]);

  async function perform(operation: () => Promise<void>) {
    if (pending) return;
    setPending(true);
    setProblem("");
    try {
      await operation();
    } catch (err) {
      setProblem(errorMessage(err));
    } finally {
      setPending(false);
    }
  }

  function start(source: Source) {
    void perform(async () => {
      setRun(await request<Run>("/runs", source === "demo" ? { source } : { source, year: Number(year) }));
    });
  }

  function action(next: Action) {
    if (!run) return;
    if (next === "discard" && !window.confirm("Discard this wizard run? Original files are kept, but you will need to import again.")) return;
    void perform(async () => {
      setRun(await request<Run | null>(`/runs/${run.id}/actions`, { action: next }));
      if (next === "discard" || next === "preview") setPreview(null);
    });
  }

const activeStep = !run ? 0 : run.status === "results" ? 3 : run.status === "review" ? 2 : 1;
  const provisional = settings && (run?.year ?? Number(year)) === settings.current_year && run?.source !== "demo";

  useEffect(() => {
    window.scrollTo(0, 0);
  }, [activeStep]);

  return <>
    <header className="site-header">
      <div className="brand"><span className="mark" aria-hidden="true">AT</span>
        <div><strong>Tax filing wizard</strong><small>E-Trade · Austria</small></div>
      </div>
      <div className="header-actions">
        {!closed && run && <span className="year-tag">Tax year {run.year}</span>}
        {!closed && settings && <button className="text-button" disabled={pending || inProgress}
          onClick={() => void perform(async () => { await request("/quit", {}); setClosed(true); })}>Quit</button>}
      </div>
    </header>
    <main className="workspace">
      {closed ? <section className="panel"><h1>Wizard closed</h1><p>You can close this browser tab.</p></section> : <>
        <nav aria-label="Wizard steps"><ol className="steps">
          {steps.map((step, index) => <li key={step} aria-current={index === activeStep ? "step" : undefined}>
            <span aria-hidden="true">{index + 1}</span>{step}
          </li>)}
        </ol></nav>
        {run?.source === "demo" && <p className="demo"><strong>DEMO</strong> Synthetic records · not for filing</p>}
        {provisional && <p className="demo" role="note">
          <strong>Provisional</strong> This tax year is not finished. The result only covers transactions to date.
        </p>}
        {problem && <p className="message" role="alert">{problem}</p>}
        {!settings && !problem && <p role="status">Connecting to the local wizard…</p>}
        {settings && !run && <section className="panel">
          <p className="eyebrow">01 / Tax year</p>
          <h1>Choose a tax year</h1>
          <p>Review the gains and losses for one Austrian tax year and one security. The wizard does not file a return.</p>
          <form onSubmit={(event) => {
            event.preventDefault();
            const source = ((event.nativeEvent as SubmitEvent).submitter as HTMLButtonElement | null)?.value as Source;
            start(source || "existing");
          }}>
            <label htmlFor="tax-year">Tax year</label>
            <input type="number" id="tax-year" min="1" max={settings.current_year} required value={year}
              onChange={(event) => setYear(event.target.value)} />
            <div className="actions">
              <button className="primary" type="submit" value="etrade" disabled={pending}>Start with E-Trade</button>
              <button type="submit" value="existing" disabled={pending}>Use existing files</button>
              <button type="submit" value="manual" disabled={pending}>Select files manually</button>
              <button type="button" onClick={() => start("demo")} disabled={pending}>Try the demo</button>
            </div>
          </form>
          <aside><strong>Runs on this computer</strong>
            <p>Existing files stay on disk. Previewing real records may request exchange rates from the ECB, but does not contact E-Trade. The {settings.demo_year} demo uses fixed rates and separate temporary synthetic files, not your own records or saved session.</p>
          </aside>
        </section>}
        {run && activeStep === 1 && <section className="panel">
          <p className="eyebrow">02 / Import</p>
          <h1>{{ demo: "Import demo records", existing: "Review the files to import",
            manual: "Select your broker exports", etrade: "Import from E-Trade" }[run.source]}</h1>
          <div aria-live="polite">
            {run.status === "scanning" && <p>Looking for supported exports under the input directory…</p>}
            {run.status === "working" && <p>{run.source === "demo" ? "Creating synthetic broker files and calculating the preview…" : "Loading your files, resolving exchange rates and calculating the preview…"}</p>}
            {run.status === "login" && <p>Waiting for you to sign in…</p>}
            {run.status === "uploading" && <p>Checking the selected file…</p>}
            {run.source === "etrade" && <ul className="files">
              {run.progress?.map(({ step, state, done, total }) => <li key={step}>
                <strong>{step}</strong> · {state}{done !== null && total !== null && ` (${done}/${total})`}
              </li>)}
            </ul>}
          </div>
          {run.error && <p role="alert" className="message">{run.error.message}</p>}
          {run.source === "etrade" && <aside>
            <strong>Sign in only in the separate Chromium window</strong>
            <p>Check its E-Trade address before entering your credentials or MFA. Automated access may be restricted by E-Trade’s terms of use. The wizard requests Benefit History, sell orders, option exercise confirmations and RSU confirmations if the workbook lacks releases.</p>
            {!inProgress && run.saved_session && <button disabled={pending} onClick={() => {
              if (!window.confirm("Remove the local saved session? This does not revoke the session at E-Trade.")) return;
              void perform(async () => {
                await request("/session/etrade", { confirm: true }, "DELETE");
                const next = await request<Settings>("/wizard");
                setSettings(next);
                setRun(next.run);
              });
            }}>Forget saved session</button>}
          </aside>}
          {run.status === "import" && run.source === "manual" && !run.actions.includes("review") && <>
            <p>Select the E-Trade Benefit History expanded workbook, the sell orders workbook, and any option exercise PDFs. RSU and ESPP confirmations are used as evidence; release PDFs are needed if Benefit History has no Restricted Stock sheet.</p>
            <label htmlFor="broker-files">Choose XLSX and PDF exports</label>
            <input id="broker-files" className="file-picker" type="file" multiple accept=".xlsx,.pdf"
              disabled={pending} onChange={(event) => {
                const chosen = Array.from(event.target.files ?? []);
                event.target.value = "";
                void perform(async () => {
                  for (const file of chosen) setRun(await upload(run.id, file));
                });
              }} />
          </>}
          {run.status === "import" && run.source === "demo" &&
            <p>Use synthetic Benefit History, sell orders and option confirmations. No network access is needed after setup.</p>}
          {run.status === "import" && run.source === "existing" &&
            <p>Use the workbooks and PDFs already stored in the input directory. No other imports are merged in.</p>}
          {run.status === "import" && run.source !== "demo" && <>
              <h2>Recognized files</h2>
              {!run.recognized.length && <p>No supported files have been staged yet.</p>}
              {!!run.recognized.length && <ul className="files">{run.recognized.map((file) => <li key={file}>{file}</li>)}</ul>}
              {!!run.ignored.length && <details><summary>Ignored items <span className="count">{run.ignored.length}</span></summary>
                <ul className="files">{run.ignored.map(({ file, reason }) => <li key={file}>{file}<small>{reason}</small></li>)}</ul>
              </details>}
          </>}
          <div className="actions">
            {run.actions.includes("preview") && <button className="primary" disabled={pending || (run.source === "existing" && !run.recognized.length)}
              onClick={() => action("preview")}>Calculate preview</button>}
            {run.actions.includes("review") && <button className="primary" disabled={pending} onClick={() => action("review")}>Return to review</button>}
            {run.actions.includes("login") && <button className="primary" disabled={pending} onClick={() => action("login")}>Sign in to E-Trade</button>}
            {run.actions.includes("use_saved") && <button disabled={pending} onClick={() => action("use_saved")}>Use saved session</button>}
            {run.actions.includes("cancel") && <button disabled={pending} onClick={() => action("cancel")}>Cancel at next safe point</button>}
            {run.status === "failed" && <button className="primary" disabled={pending} onClick={() => action("retry")}>Retry</button>}
            {run.source === "etrade" && run.error && !inProgress && <button disabled={pending} onClick={() => {
              if (!window.confirm("Discard this import’s staged downloads and switch to manual import?")) return;
              void perform(async () => {
                await request(`/runs/${run.id}/actions`, { action: "discard" });
                setRun(null);
                setRun(await request<Run>("/runs", { source: "manual", year: run.year }));
              });
            }}>Switch to manual import</button>}
            {!inProgress && <button disabled={pending} onClick={() => action("discard")}>Back to tax year</button>}
          </div>
        </section>}
        {run && canReview && !report && <p role="status">Loading the reviewed transactions…</p>}
        {run && report && activeStep === 2 && <section className="panel panel-wide">
          <p className="eyebrow">03 / Review</p>
          <h1>Review your transactions</h1>
          <p>Check this coverage against your broker records before confirming. A successful calculation does not mean the history is complete.</p>
          <dl className="metrics">
            <div><dt>Opening shares</dt><dd>{report.opening_shares}</dd>
              <dd><small className="font-normal">Shares held on 01.01.{run.year} from earlier acquisitions. 0 means you held none before this year.</small></dd>
            </div>
            <div><dt>Opening average cost (EUR)</dt><dd>{report.opening_average_eur}</dd></div>
            <div><dt>Included transaction dates</dt>
              <dd><time dateTime={report.date_range[0]}>{formatDate(report.date_range[0])}</time>
                {report.date_range[0] !== report.date_range[1] && <> – <time dateTime={report.date_range[1]}>{formatDate(report.date_range[1])}</time></>}
              </dd>
              {report.excluded > 0 && <dd><small className="font-normal">{report.excluded} later {report.excluded === 1 ? "transaction" : "transactions"} not included.</small></dd>}
            </div>
          </dl>
          {[...report.transactions, ...report.earlier].some((row) => row.warnings.length > 0) &&
            <aside><strong>Check the highlighted transactions below</strong></aside>}
          <Transactions title={`Activity in ${run.year}`} rows={report.transactions} />
          <p>Earlier acquisitions can affect the cost of shares sold this year but are not taxed again.</p>
          <Transactions title="Earlier events behind the opening position" rows={report.earlier} />
          <div className="actions">
            <button className="primary" disabled={pending} onClick={() => action("confirm")}>Confirm review</button>
            <button disabled={pending} onClick={() => action("back_to_import")}>Back to import</button>
          </div>
        </section>}
        {run && report && activeStep === 3 && <section className="panel">
          <p className="eyebrow">04 / Results</p>
          <h1>Capital gains and losses</h1>
          <p>Reviewed Austrian EUR calculation for tax year {run.year}. These figures do not represent your final tax liability.</p>
          {report.fx_pending && <>
            <p className="demo" role="note">Some amounts are provisional because the exchange rate has not been published yet. Recalculate to check for new rates and review the updated transactions.</p>
            <Transactions title="Transactions with provisional exchange rates"
              rows={[...report.earlier, ...report.transactions].filter((row) => row.fx_pending)} />
          </>}
          <dl className="result-values">
            <div><dt>Realized gains</dt><dd>{report.display.gains} EUR</dd></div>
            <div><dt>Realized losses</dt><dd>{report.display.losses} EUR</dd></div>
            <div><dt>Net capital gains or losses</dt><dd>{report.display.net} EUR</dd></div>
          </dl>
          <p>Filing fields and document exports are not yet available in the wizard.</p>
          <div className="actions">
            {run.actions.includes("preview") && <button disabled={pending} onClick={() => action("preview")}>Recalculate</button>}
            <button className="primary" disabled={pending} onClick={() => action("review")}>Back to review</button>
            <button disabled={pending} onClick={() => action("discard")}>Start a new run</button>
          </div>
        </section>}
        <footer>Local session · no account or telemetry</footer>
      </>}
    </main>
  </>;
}
