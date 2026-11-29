'use client';

import Link from 'next/link';
import { useCallback, useEffect, useState } from 'react';
import { fetchWithAuth } from '@/lib/auth';

type DeliveryTask = {
  id: number; conversation_id: number; subject: string; client: string; created_at: string;
  reference?: { reference?: string } | null;
  issue: { kind: string; recipient: string; status_code: string; reason: string; matched: boolean };
};
type Page = { count: number; next: string | null; results: DeliveryTask[] };

export function EmailDeliveryTasks({ conversationId, refreshKey = 0, onChanged, onBusyChange }: {
  conversationId?: number; refreshKey?: number; onChanged?: () => void; onBusyChange?: (busy: boolean) => void;
}) {
  const [page, setPage] = useState(1);
  const [data, setData] = useState<Page | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [revision, setRevision] = useState(0);
  const [editing, setEditing] = useState<number | null>(null);
  const [outcome, setOutcome] = useState('reviewed');
  const [note, setNote] = useState('');
  const [address, setAddress] = useState('');
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => {
    const query = new URLSearchParams({ page: String(page), page_size: '10' });
    if (conversationId) query.set('conversation_id', String(conversationId));
    return fetchWithAuth(`/api/support-conversations/email-failures/?${query}`);
  }, [page, conversationId]);
  useEffect(() => {
    if (editing !== null) return;
    let active = true;
    setData(null); setError('');
    load().then((value: Page) => {
      if (!value || !Array.isArray(value.results) || typeof value.count !== 'number' || value.results.some((row) => !row.issue)) throw new Error('Invalid delivery task page');
      if (active) setData(value);
    })
      .catch(() => { if (active) setError('Não foi possível carregar as falhas de entrega. Tente atualizar.'); });
    return () => { active = false; };
  }, [load, revision, refreshKey, editing]);
  async function resolve(row: DeliveryTask) {
    setBusy(true); onBusyChange?.(true); setError(''); setNotice('');
    try {
      const result = await fetchWithAuth(`/api/support-conversations/${row.conversation_id}/email-delivery-resolve/`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ report_id: row.id, outcome, note, ...(outcome === 'corrected_address' ? { address } : {}) }),
      });
      setNotice(result.detail); setEditing(null); setNote(''); setAddress('');
      if (data?.results.length === 1 && page > 1) setPage(page - 1);
      else setRevision((value) => value + 1);
      onChanged?.();
    } catch { setError('Não foi possível registar. Confirme os dados e atualize se outro colega já tratou esta tarefa.'); }
    finally { setBusy(false); onBusyChange?.(false); }
  }
  return <section aria-label="Falhas de entrega de email" className="space-y-4 rounded-2xl border border-amber-200 bg-amber-50/40 p-4 sm:p-5">
    <header className="flex flex-wrap items-center justify-between gap-3"><div><h2 className="font-semibold text-brand-950">Emails por entregar</h2><p className="mt-1 text-xs text-slate-600">Confirme o contacto, use outro canal ou registe o seguimento. Não há reenvio automático.</p></div><button type="button" disabled={busy} onClick={() => setRevision((value) => value + 1)} className="rounded-lg border bg-white px-3 py-2 text-xs">Atualizar falhas</button></header>
    {error ? <p role="alert" className="text-sm text-red-800">{error}</p> : null}
    {notice ? <p role="status" className="text-sm text-brand-800">{notice}</p> : null}
    {!data && !error ? <p role="status" className="text-sm">A verificar entregas…</p> : null}
    {data?.count === 0 ? <p className="text-sm text-slate-600">Sem falhas de entrega por tratar.</p> : null}
    {data?.results.map((row) => <article key={row.id} className="rounded-xl border bg-white p-4">
      <div className="flex flex-wrap justify-between gap-3"><div className="min-w-0"><p className="text-xs font-semibold text-amber-800">{row.issue.kind === 'failed' ? 'Entrega recusada' : row.issue.kind === 'delayed' ? 'Entrega atrasada' : 'Devolução a verificar'}{row.issue.status_code ? ` · ${row.issue.status_code}` : ''}</p><h3 className="mt-1 break-words font-semibold text-brand-950">{row.client}</h3><p className="break-words text-sm text-slate-600">{row.reference?.reference ? `${row.reference.reference} · ` : ''}{row.subject}</p><p className="mt-1 break-all text-xs text-slate-500">{row.issue.recipient || 'Destinatário por confirmar'} · {new Date(row.created_at).toLocaleString('pt-MZ', { timeZone: 'Africa/Maputo' })}</p></div><Link href={`/admin/apoio?conversa=${row.conversation_id}&canal=email`} className="self-start rounded-lg border px-3 py-2 text-xs font-semibold text-brand-800">Abrir email</Link></div>
      <p className="mt-3 text-sm text-slate-700">{row.issue.reason}</p>
      {!row.issue.matched ? <p className="mt-1 text-xs text-amber-900">Envio original não identificado com segurança. Verifique no Zoho; nenhum envio foi marcado como falhado por associação automática.</p> : null}
      {editing === row.id ? <form onSubmit={(event) => { event.preventDefault(); void resolve(row); }} className="mt-4 space-y-3 border-t pt-3"><label className="block text-xs">Ação realizada<select aria-label="Ação realizada" value={outcome} disabled={busy} onChange={(event) => setOutcome(event.target.value)} className="mt-1 w-full rounded-lg border p-2"><option value="reviewed">Verificado no Zoho / seguimento combinado</option><option value="resent">Reenvio efetuado e verificado</option><option value="alternative">Cliente contactado por outro canal</option>{row.issue.matched ? <option value="corrected_address">Corrigir endereço deste atendimento</option> : null}</select></label>{outcome === 'corrected_address' ? <label className="block text-xs">Endereço correto<input required type="email" value={address} disabled={busy} onChange={(event) => setAddress(event.target.value)} className="mt-1 w-full rounded-lg border p-2" /></label> : null}<label className="block text-xs">Resultado e próximo passo<textarea required minLength={5} maxLength={1000} rows={3} disabled={busy} value={note} onChange={(event) => setNote(event.target.value)} className="mt-1 w-full rounded-lg border p-2" /></label><p className="text-xs text-slate-500">Regista o responsável e encerra apenas esta tarefa. Não confirma entrega, não envia email e não altera a aprovação da proposta.</p><div className="flex gap-2"><button disabled={busy} type="submit" className="rounded-lg bg-brand-900 px-3 py-2 text-xs font-semibold text-white">Registar seguimento</button><button disabled={busy} type="button" onClick={() => setEditing(null)} className="rounded-lg border px-3 py-2 text-xs">Cancelar</button></div></form> : <button type="button" disabled={busy} onClick={() => { setEditing(row.id); setOutcome('reviewed'); setNote(''); setAddress(''); }} className="mt-3 rounded-lg bg-brand-900 px-3 py-2 text-xs font-semibold text-white">Tratar falha de entrega</button>}
    </article>)}
    {data && data.count > 0 ? <nav aria-label="Paginação das falhas de entrega" className="flex flex-wrap items-center justify-between gap-2 text-xs"><span>{data.count} tarefa(s) · Página {page}</span><div className="flex gap-2"><button type="button" disabled={busy || page === 1} onClick={() => { setEditing(null); setPage(page - 1); }} className="rounded-lg border bg-white px-3 py-2">Anterior</button><button type="button" disabled={busy || !data.next} onClick={() => { setEditing(null); setPage(page + 1); }} className="rounded-lg border bg-white px-3 py-2">Seguinte</button></div></nav> : null}
  </section>;
}
