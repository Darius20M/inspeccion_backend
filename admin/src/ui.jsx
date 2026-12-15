import { useEffect, useRef, useState } from 'react';
import { Activity, AlertCircle, ArrowLeft, ArrowRight, Check, ChevronLeft, ChevronRight, CircleHelp, LoaderCircle, X } from 'lucide-react';
import { api, explain } from './api';

export function Brand() {
  return <div className="brand"><span className="brand-mark"><Activity size={22} strokeWidth={2.6} /></span><span>revvy<span className="brand-period">.</span></span></div>;
}

export function Button({ children, variant = 'secondary', busy, className = '', ...props }) {
  return <button {...props} disabled={props.disabled || busy} className={`button ${variant} ${className}`}>
    {busy && <LoaderCircle className="spin" size={16} />}{children}
  </button>;
}

export function Box({ children, title, description, extra, className = '' }) {
  return <section className={`box ${className}`}>
    {title && <div className="box-head"><div><h2>{title}</h2>{description && <p>{description}</p>}</div>{extra}</div>}
    {children}
  </section>;
}

export function Alert({ children }) {
  return <div className="alert" role="alert"><AlertCircle size={18} /> <span>{children}</span></div>;
}

export function Empty({ children }) { return <div className="empty"><CircleHelp size={23} /><p>{children}</p></div>; }

export function useResource(path) {
  const [revision, setRevision] = useState(0);
  const [record, setRecord] = useState(null);
  useEffect(() => {
    if (!path) return;
    let active = true;
    api(path).then(data => { if (active) setRecord({ path, revision, data }); }, error => {
      if (active) setRecord({ path, revision, error });
    });
    return () => { active = false; };
  }, [path, revision]);
  const current = record?.path === path ? record : null;
  return { data: current?.data, error: current?.revision === revision ? current.error : undefined,
    loading: !!path && current?.revision !== revision, reload: () => setRevision(value => value + 1) };
}

export function Resource({ state, children }) {
  if (state.error) return <div className="resource-message"><Alert>{explain(state.error)}</Alert><Button onClick={state.reload}>Reintentar</Button></div>;
  if (state.data === undefined) return state.loading ? <div className="resource-message" role="status"><LoaderCircle className="spin" size={20} /> Cargando…</div> : null;
  return children(state.data);
}

const labels = {
  approved: 'Aprobado', active: 'Activo', pending: 'Pendiente', rejected: 'Rechazado', suspended: 'Suspendido',
  customer: 'Cliente', evaluator: 'Evaluador', company: 'Empresa',
  CUSTOMER: 'Cliente', EVALUATOR: 'Evaluador', PLATFORM_ADMIN: 'Administrador',
};
export const label = value => labels[value] || value || '—';
export function Badge({ value, labelText }) {
  return <span className={`badge ${['approved', 'active'].includes(value) ? 'positive' : value === 'pending' ? 'wait' : ['rejected','suspended'].includes(value) ? 'negative' : ''}`}>{labelText || label(value)}</span>;
}
export const initials = (name = '') => name.trim().split(/\s+/).slice(0, 2).map(word => word[0]).join('').toUpperCase() || 'R';
export function Avatar({ name, tone = 'sage' }) { return <span className={`avatar ${tone}`}>{initials(name)}</span>; }
export const integer = value => new Intl.NumberFormat('es-DO').format(value);
export function dateTime(value) {
  return new Intl.DateTimeFormat('es-DO', { dateStyle: 'short', timeStyle: 'short', timeZone: 'America/Santo_Domingo' }).format(new Date(value));
}

export function Pager({ offset, size, total, hasMore, onChange }) {
  return <div className="pager">
    <span>{total != null ? total ? `${offset + 1}–${Math.min(offset + size, total)} de ${integer(total)}` : '0 resultados'
      : `Página ${Math.floor(offset / size) + 1}`}</span>
    <div><Button aria-label="Página anterior" disabled={!offset} onClick={() => onChange(Math.max(0, offset - size))}><ChevronLeft size={16} /></Button>
      <Button aria-label="Página siguiente" disabled={total != null ? offset + size >= total : !hasMore} onClick={() => onChange(offset + size)}><ChevronRight size={16} /></Button></div>
  </div>;
}

export function Confirm({ value, onClose, onDone }) {
  const dialog = useRef(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  async function confirm() {
    setBusy(true); setError(null);
    try { await value.run(); onDone(); }
    catch (issue) { setError(issue); setBusy(false); }
  }
  return <dialog ref={dialog} className="dialog" onCancel={event => { event.preventDefault(); if (!busy) onClose(); }}>
    <div className="dialog-head"><h2>{value.title}</h2><Button aria-label="Cerrar" disabled={busy} onClick={onClose}><X size={19} /></Button></div>
    <p>{value.description}</p>
    {error && <Alert>{explain(error)}</Alert>}
    <div className="actions"><Button disabled={busy} onClick={onClose}>Volver</Button>
      <Button variant={value.danger ? 'danger' : 'primary'} busy={busy} onClick={confirm}>{value.label || 'Confirmar'}</Button></div>
  </dialog>;
}

export function BackLink({ onClick, children }) { return <button className="text-button" type="button" onClick={onClick}><ArrowLeft size={16} />{children}</button>; }
export function TextAction({ page, children }) { return <a className="text-button" href={'#' + page}>{children}<ArrowRight size={15} /></a>; }
export function Success({ children }) { return <div role="status" className="success"><Check size={17} />{children}</div>; }
