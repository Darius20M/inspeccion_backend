import { useEffect, useRef, useState } from 'react';
import { api, explain, query } from './api';
import { Alert, Box, Button, Empty, Pager, Resource, dateTime, useResource } from './ui';

const categories = { report:'Informe', payment:'Pago', service:'Servicio', other:'Otro' };
const size = 20;

export function BookingSupport() {
  const [status, setStatus] = useState('open');
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState(null);
  const [notice, setNotice] = useState('');
  const resource = useResource('/admin/booking-support-cases' + query({ status, offset, limit:size }));

  function reset(nextStatus, nextOffset) {
    setStatus(nextStatus);
    setOffset(nextOffset);
    setSelected(null);
    setNotice('');
  }

  return <>
    <Box title="Consultas de evaluaciones" extra={<label>Estado <select value={status} onChange={event => reset(event.target.value, 0)}>
      <option value="open">En revisión</option><option value="resolved">Respondidas</option><option value="">Todas</option>
    </select></label>}>
      {notice && <p role="status">{notice}</p>}
      <Resource state={resource}>{({ items, total }) => <>
        {items.length ? <div className="table-wrap"><table><thead><tr>
          <th>Referencia</th><th>Motivo</th><th>Evaluación</th><th>Recibida</th><th>Estado</th><th>Acción</th>
        </tr></thead><tbody>{items.map(item => <tr key={item.id}>
          <td>{item.id.slice(0, 8).toUpperCase()}</td><td>{categories[item.category]}</td><td>{item.service_name}</td>
          <td>{dateTime(item.created_at)}</td><td>{item.resolved_at ? 'Respondida' : 'En revisión'}</td>
          <td><Button onClick={() => setSelected(item)} aria-expanded={selected?.id === item.id}>Ver consulta</Button></td>
        </tr>)}</tbody></table></div> : <Empty>No hay consultas con este estado.</Empty>}
        <Pager offset={offset} size={size} total={total} onChange={next => reset(status, next)} />
      </>}</Resource>
    </Box>
    {selected && <CaseDetail key={selected.id} item={selected} onClose={() => setSelected(null)} onDone={() => {
      setSelected(null);
      setNotice('La respuesta está disponible para el cliente.');
      if (status === 'open' && offset > 0 && resource.data?.items.length === 1) setOffset(Math.max(0, offset - size));
      resource.reload();
    }} />}
  </>;
}

function CaseDetail({ item, onClose, onDone }) {
  const detail = useRef(null);
  const [reply, setReply] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => { detail.current?.focus(); }, []);

  async function respond(event) {
    event.preventDefault();
    if (busy) return;
    if (reply.trim().length < 10) { setError('Escribe al menos 10 caracteres.'); return; }
    setBusy(true);
    setError('');
    try {
      await api(`/admin/booking-support-cases/${item.id}/response`, { method:'PUT', body:{ response:reply.trim() } });
      onDone();
    } catch (issue) {
      setError(issue.code === 'BOOKING_SUPPORT_ALREADY_RESOLVED' ? 'Otro administrador respondió esta consulta. Actualiza la lista.' : explain(issue));
    } finally { setBusy(false); }
  }

  return <section ref={detail} tabIndex={-1} aria-label="Detalle de la consulta"><Box title={`${categories[item.category]} · ${item.id.slice(0, 8).toUpperCase()}`}
    extra={<Button disabled={busy} onClick={onClose}>Cerrar detalle</Button>}>
    <dl className="support-context">
      <div><dt>Cita</dt><dd>{item.booking_id}</dd></div>
      <div><dt>Servicio</dt><dd>{item.service_name}</dd></div>
      <div><dt>Fecha de la cita</dt><dd>{dateTime(item.booked_for)}</dd></div>
      <div><dt>Evaluador</dt><dd>{item.evaluator_name}</dd></div>
      <div><dt>Estado de la reserva</dt><dd>{item.booking_status === 'cancelled' ? 'Cancelada' : 'Confirmada'}</dd></div>
    </dl>
    <div className="support-message"><strong>Consulta del cliente</strong><p>{item.description}</p></div>
    {item.resolved_at ? <div className="support-message"><strong>Respuesta de soporte · {dateTime(item.resolved_at)}</strong><p>{item.response}</p></div>
      : <form className="support-reply" onSubmit={respond}>
        <label>Respuesta al cliente<textarea value={reply} onChange={event => setReply(event.target.value)} maxLength={1500} disabled={busy} rows={4} /></label>
        {error && <Alert>{error}</Alert>}
        <Button variant="primary" type="submit" busy={busy}>Enviar respuesta</Button>
      </form>}
  </Box></section>;
}
