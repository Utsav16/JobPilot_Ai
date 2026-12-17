// Documents: keyword search over the RAG chunks, and the document list grouped by kind.
import { useMemo, useState, type FormEvent, type SyntheticEvent } from 'react';
import type { SearchResult } from '../lib/adapter';
import { highlightRuns } from '../lib/search';
import { label } from '../lib/safe';
import { fmtDay } from '../lib/time';
import { DOCUMENT_KIND, type DocumentRow } from '../lib/types';
import { useApp } from '../store';
import { Badge, Empty, ExtLink } from '../ui/common';

function Highlighted({ text, terms }: { text: string; terms: string[] }) {
  return <>{highlightRuns(text, terms).map((r, i) => (r.hit ? <mark key={i}>{r.text}</mark> : <span key={i}>{r.text}</span>))}</>;
}

export function DocumentsView() {
  const { db, ix, adapter } = useApp();
  const [q, setQ] = useState('');
  const [kind, setKind] = useState('all');
  const [company, setCompany] = useState('all');
  const [result, setResult] = useState<SearchResult | null>(null);
  const [searching, setSearching] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const search = async (e: FormEvent) => {
    e.preventDefault();
    if (!q.trim()) { setErr('Type a few words to search for.'); return; }
    setErr(null);
    setSearching(true);
    try {
      setResult(await adapter.search({ text: q, kinds: kind === 'all' ? undefined : [kind], company_id: company === 'all' ? null : Number(company), k: 12 }));
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setSearching(false);
    }
  };

  const byKind = useMemo(() => {
    const m = new Map<string, DocumentRow[]>();
    for (const d of db.documents) m.set(d.kind, [...(m.get(d.kind) ?? []), d]);
    for (const list of m.values()) list.sort((a, b) => (b.updated_at ?? '').localeCompare(a.updated_at ?? ''));
    return DOCUMENT_KIND.filter((k) => m.has(k)).map((k) => ({ kind: k, docs: m.get(k)! }))
      .concat([...m.keys()].filter((k) => !(DOCUMENT_KIND as readonly string[]).includes(k)).map((k) => ({ kind: k as DocumentRow['kind'], docs: m.get(k)! })));
  }, [db.documents]);
  const docCompanies = [...new Set(db.documents.map((d) => d.company_id).filter((x): x is number => x !== null))]
    .map((id) => ix.companies.get(id)).filter((c) => !!c).sort((a, b) => a!.name.localeCompare(b!.name));

  return (
    <section className="section" aria-labelledby="docs-h">
      <div className="section-head"><h1 id="docs-h">Documents <span className="count">{db.documents.length}</span></h1></div>
      <form className="card search-card" role="search" onSubmit={search} aria-label="Search documents">
        <div className="filters">
          <label className="field-inline grow"><span className="sr-only">Search text</span>
            <input type="search" value={q} placeholder="e.g. schema drift text-to-SQL" onChange={(e) => setQ(e.target.value)} data-field="search" />
          </label>
          <select aria-label="Document kind" value={kind} onChange={(e) => setKind(e.target.value)}>
            <option value="all">All kinds</option>
            {DOCUMENT_KIND.map((k) => <option key={k} value={k}>{label(k)}</option>)}
          </select>
          <select aria-label="Company" value={company} onChange={(e) => setCompany(e.target.value)}>
            <option value="all">All companies</option>
            {docCompanies.map((c) => <option key={c!.id} value={c!.id}>{c!.name}</option>)}
          </select>
          <button type="submit" className="btn btn-primary" disabled={searching} data-action="search">{searching ? 'Searching…' : 'Search'}</button>
        </div>
        <p className="meta"><Badge tone="info">Keyword search</Badge> Matches the words you type, not their meaning: semantic search needs a query embedding, which the browser cannot make.</p>
        {err && <p className="field-error" role="alert">{err}</p>}
        {result && (
          <div className="results" data-role="search-results">
            <p className="meta">{result.label}. {result.hits.length} result{result.hits.length === 1 ? '' : 's'} for {result.terms.map((t) => `"${t}"`).join(', ') || 'nothing'}.</p>
            {result.hits.length === 0 ? <Empty>No passages contain these words.</Empty> : (
              <ol className="hits-list">
                {result.hits.map((h) => (
                  <li key={h.chunk_id} className="hit">
                    <p className="hit-head"><Badge tone="neutral">{label(h.kind)}</Badge> <strong>{h.title}</strong> <span className="meta">score {Math.round(h.score)}</span></p>
                    <p className="hit-text"><Highlighted text={h.content.length > 600 ? h.content.slice(0, 600) + '…' : h.content} terms={result.terms} /></p>
                  </li>
                ))}
              </ol>
            )}
          </div>
        )}
      </form>
      {byKind.length === 0 ? <Empty>No documents yet. Run ingest to add your profile, resume and stories.</Empty> : (
        <div className="doc-groups">
          {byKind.map((g) => (
            <section key={g.kind} className="card doc-group" aria-labelledby={`kind-${g.kind}`}>
              <h2 id={`kind-${g.kind}`} className="card-title">{label(g.kind)} <span className="count">{g.docs.length}</span></h2>
              <ul className="list">{g.docs.map((d) => <DocItem key={d.id} d={d} />)}</ul>
            </section>
          ))}
        </div>
      )}
    </section>
  );
}

function DocItem({ d }: { d: DocumentRow }) {
  const { ix, adapter, tz, now } = useApp();
  const [content, setContent] = useState<string | null>(typeof d.content === 'string' ? d.content : null);
  const [loading, setLoading] = useState(false);
  const company = d.company_id !== null ? ix.companies.get(d.company_id) : undefined;
  const open = async (e: SyntheticEvent<HTMLDetailsElement>) => {
    if (!(e.currentTarget as HTMLDetailsElement).open || content !== null || loading) return;
    setLoading(true);
    try {
      const rows = await adapter.list('documents', { where: { id: d.id }, columns: ['id', 'content'] });
      setContent(typeof rows[0]?.content === 'string' ? rows[0].content : '');
    } catch {
      setContent('');
    } finally {
      setLoading(false);
    }
  };
  return (
    <li className="doc-item" data-document-id={d.id}>
      <details onToggle={open}>
        <summary>
          <span className="grow">{d.title}</span>
          <span className="meta">{company ? `${company.name} · ` : ''}{fmtDay(d.updated_at, tz, now)}</span>
        </summary>
        {d.source_url && <p className="meta"><ExtLink href={d.source_url}>Source</ExtLink></p>}
        {loading ? <p className="meta">Loading…</p> : <p className="pre doc-content">{content ?? ''}</p>}
      </details>
    </li>
  );
}
