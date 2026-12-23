import { useState } from "react";
import type { ReactNode } from "react";
import type { Action, Reference, Report, Row, Run } from "./api";
import { formatDate } from "./dates";

const downloads: Record<string, string> = {
  report: "Tax report PDF",
  merged: "Merged evidence PDF",
  zip: "Complete ZIP",
  transactions: "Transaction CSV",
};

export function referenceText(ref: Reference): string {
  return [ref.file, ref.sheet, ref.rows.length ? `rows ${ref.rows.join(", ")}` : ""]
    .filter(Boolean).join(" · ");
}

function References({ row, run }: { row: Row; run: Run }) {
  const key = `evidence-${row.evidence_number}`;
  return <div className="source-details">
    <span>{row.source ? referenceText(row.source) : "No E-Trade file linked"}</span>
    {row.confirmation && <small>Confirmation: {referenceText(row.confirmation)}</small>}
    {row.warnings.map((message) => <small className="row-warning" key={message}><b>Check:</b> {message}</small>)}
    {row.evidence_number && <small>
      {run.export?.artifacts.includes(key)
        ? <a href={`/api/runs/${run.id}/artifacts/${key}`}>{row.evidence_number}</a>
        : row.evidence_number}
    </small>}
  </div>;
}

function Sales({ rows, report, run }: { rows: Row[]; report: Report; run: Run }) {
  const ledger = new Map([...report.earlier, ...report.transactions].map((row) => [row.id, row]));
  if (!rows.length) return <p>No contributing sales.</p>;
  return <>{rows.map((sale) => <details key={sale.id} className="sale" id={`sale-${sale.id}`} data-event={sale.id}>
    <summary><time dateTime={sale.date}>{formatDate(sale.date)}</time> · <span className="sale-amount">{sale.realized} EUR</span></summary>
    <dl className="metrics">
      <div><dt>Shares sold</dt><dd>{sale.shares}</dd></div>
      <div><dt>Sale price (USD/share)</dt><dd>{sale.price_usd}</dd></div>
      <div><dt>USD to EUR rate</dt><dd>{sale.rate}</dd></div>
      <div><dt>Proceeds (EUR)</dt><dd>{sale.proceeds_eur}</dd></div>
      <div><dt>Moving average before sale (EUR/share)</dt><dd>{sale.average_before}</dd></div>
      <div><dt>Realized gain or loss (EUR)</dt><dd>{sale.realized}</dd></div>
    </dl>
    <References row={sale} run={run} />
    <h3>Acquisitions behind the moving average</h3>
    <ul className="files">{sale.acquisitions.map((id) => {
      const acquisition = ledger.get(id);
      return acquisition && <li key={id}><time dateTime={acquisition.date}>{formatDate(acquisition.date)}</time> · {acquisition.shares} shares · {acquisition.price_eur} EUR/share
        <References row={acquisition} run={run} />
      </li>;
    })}</ul>
  </details>)}</>;
}

export function Results({ report, run, pending, action, provisionalRows }: {
  report: Report;
  run: Run;
  pending: boolean;
  provisionalRows: ReactNode;
  action: (next: Action, fetchConfirmations?: boolean) => void;
}) {
  const [copied, setCopied] = useState("");
  const [fetchConfirmations, setFetchConfirmations] = useState(false);
  const sales = report.transactions.filter((row) => row.type === "SELL");
  const verifiedYear = [2021, 2023, 2024, 2025].includes(run.year);
  const exporting = run.status === "exporting";

  return <section className="panel panel-wide">
    <p className="eyebrow">04 / Results</p>
    <h1>Capital gains and losses</h1>
    <p>Reviewed Austrian EUR calculation for tax year {run.year}. These figures do not represent your final tax liability.</p>
    {report.fx_pending && <>
      <p className="demo" role="note">Some amounts are provisional because the exchange rate has not been published yet. Recalculate to check for new rates and review the updated transactions.</p>
      {provisionalRows}
      {run.actions.includes("preview") && <button disabled={pending} onClick={() => action("preview")}>Recalculate</button>}
    </>}
    <h2>FinanzOnline / E1kv</h2>
    <p>Section 1.3.2 · Einkünfte aus realisierten Wertsteigerungen von Kapitalvermögen. For sales without Austrian KESt withheld, enter gains and losses separately. Do not copy the net amount.</p>
    {!verifiedYear && <p className="message" role="note">Confirm the field numbers and signs on this year’s form before filing.</p>}
    {[
      { key: "994", label: "Überschüsse 27,5 %", kind: "gains" },
      { key: "892", label: "Verluste", kind: "losses" },
    ].map(({ key, label, kind }) => {
      const value = report.filing[kind as "gains" | "losses"];
      const relevant = sales.filter((sale) => kind === "losses" ? sale.realized.startsWith("-") :
        !sale.realized.startsWith("-") && /[1-9]/.test(sale.realized));
      return <section className="filing-field" key={key}>
        <label htmlFor={`field-${key}`}>{key} · {label}</label>
        <div className="header-actions">
          <input id={`field-${key}`} value={value} readOnly onFocus={(event) => event.target.select()} />
          <button type="button" aria-label={`Copy ${key}`} onClick={() => {
            void (async () => {
              try {
                await navigator.clipboard.writeText(value);
                setCopied(`Copied ${key}.`);
              } catch {
                const input = document.getElementById(`field-${key}`) as HTMLInputElement;
                input.focus();
                input.select();
                setCopied(`Clipboard unavailable. The value for ${key} is selected; copy it manually.`);
              }
            })();
          }}>Copy</button>
        </div>
        <details>
          <summary>Show the sales behind {key}</summary>
          <Sales rows={relevant} report={report} run={run} />
        </details>
      </section>;
    })}
    <p role="status">{copied}</p>
    <dl className="result-values"><div><dt>Net capital gains or losses</dt><dd>{report.display.net} EUR</dd></div></dl>
    <p>The Austrian calculation converts each transaction into EUR using the applicable rate and averages EUR acquisition costs. Broker figures can use different currencies and cost-basis rules.</p>
    <p><a href={verifiedYear
      ? `https://formulare.bmf.gv.at/service/formulare/inter-Steuern/pdfs/${run.year}/E1kv.pdf?open=download`
      : "https://service.bmf.gv.at/service/anwend/formulare/show_mast.asp?s=E1kv"}
      target="_blank" rel="noreferrer">Official E1kv forms (BMF)</a></p>
    <h2>Prepare and save documents</h2>
    <p>The tax report summarizes the calculation. The complete ZIP also includes the E-Trade files or excerpts that show your transactions, including older ones that explain what you held at the start of the year.</p>
    {!!report.missing_confirmations.length && <>
      <h3>E-Trade confirmation PDFs not found</h3>
      <ul className="files">{report.missing_confirmations.map(({ type, date }, index) =>
        <li key={index}><time dateTime={date}>{formatDate(date)}</time> · {type === "VEST" ? "RSU release" : "ESPP purchase"}</li>)}</ul>
      <p>If a confirmation PDF is missing, the report points to the transaction in your E-Trade spreadsheet instead. This does not change the calculation.</p>
      {run.source !== "demo" && run.actions.includes("export") &&
        <label className="check-label"><input type="checkbox" checked={fetchConfirmations}
          onChange={(event) => setFetchConfirmations(event.target.checked)} /> Contact E-Trade for these confirmations before exporting</label>}
    </>}
    {exporting && <p role="status">Preparing your downloads. If you chose to fetch confirmation PDFs, check the separate E-Trade browser window.</p>}
    {run.export?.location && <p>Saved in: <code>{run.export.location}</code></p>}
    {run.export?.warnings.map((warning) => <p className="message" key={warning}>{warning}</p>)}
    {run.export?.failed && <p className="message" role="alert">Some files could not be created. You can still download the files that are ready, or retry to prepare the rest.</p>}
    <ul className="actions" aria-label="Available downloads">
      {Object.entries(downloads).filter(([key]) => run.export?.artifacts.includes(key)).map(([key, label]) =>
        <li key={key}><a className="download" href={`/api/runs/${run.id}/artifacts/${key}`}>{label}</a></li>)}
    </ul>
    <div className="actions">
      {run.actions.includes("export") && <button className="primary" disabled={pending} onClick={() => action("export", fetchConfirmations)}>Prepare exports</button>}
      {run.actions.includes("retry_export") && <button className="primary" disabled={pending} onClick={() => action("retry_export")}>Retry exports</button>}
      {run.actions.includes("review") && <button disabled={pending} onClick={() => action("review")}>Back to review</button>}
      {run.actions.includes("discard") && <button disabled={pending} onClick={() => action("discard")}>Start a new run</button>}
    </div>
  </section>;
}
