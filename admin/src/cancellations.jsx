import { useState } from 'react';
import { api, explain } from './api';
import { Alert, Box, Button, dateTime, Success } from './ui';

const fields = {
  grace_minutes: ['Gracia desde la asignación, en minutos', 5, 60],
  assigned_bps: ['Asignado, en puntos básicos', 1000, 1000],
  en_route_bps: ['En camino, en puntos básicos', 2000, 2000],
  arrived_bps: ['Llegada verificada, en puntos básicos', 3000, 3000],
  started_bps: ['Trabajo registrado, en puntos básicos', 5000, 5000],
  scheduled_window_minutes: ['Ventana de cargo de la cita, en minutos', 60, 1440],
  scheduled_bps: ['Cargo por cupo, en puntos básicos', 1000, 1000],
  cap_minor: ['Tope en centavos de la moneda del mercado', 60000],
  provider_share_bps: ['Parte del proveedor, en puntos básicos', 8000, 10000],
};
const defaults = Object.fromEntries(Object.entries(fields).map(([key, [, value]]) => [key, value]));
const recommendations = {
  insufficient_sample: 'Historial insuficiente', normal: 'Dentro del rango', warning: 'Advertencia preventiva',
  review_priority: 'Revisar prioridad', review_suspension: 'Revisar posible suspensión temporal',
};
const phases = { assigned: 'Asignado', en_route: 'En camino', arrived: 'Llegó', inspection_started: 'Inspección iniciada' };

export function CancellationOperations() {
  return <><PolicyEditor /><CancellationReview /></>;
}

function PolicyEditor() {
  const [policy, setPolicy] = useState(null);
  const [terms, setTerms] = useState(null);
  const [notice, setNotice] = useState({});
  const [busy, setBusy] = useState(false);

  async function load(event) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const path = '/admin/checkout-policies/' + ['market', 'service', 'vehicle', 'modality']
      .map(key => encodeURIComponent(form.get(key).trim())).join('/');
    setBusy(true); setNotice({}); setPolicy(null);
    try {
      const row = await api(path);
      setPolicy({ ...row, path });
      setTerms(row.rules.cancellation ?? null);
    } catch (error) { setNotice({ error: explain(error) }); }
    finally { setBusy(false); }
  }

  async function publish(event) {
    event.preventDefault();
    setBusy(true); setNotice({});
    try {
      const row = await api(policy.path, { method: 'PUT', body: { ...policy.rules, cancellation: terms } });
      setPolicy({ ...row, path: policy.path });
      setNotice({ success: `Versión ${row.version} publicada para cotizaciones nuevas.` });
    } catch (error) { setNotice({ error: explain(error) }); }
    finally { setBusy(false); }
  }

  return <Box title="Política de cancelación" description="Cambia una política existente por mercado, servicio, categoría de vehículo y modalidad. Los cargos por etapa son de prueba.">
    <form className="config-form" onSubmit={load}>
      <label>ID del mercado<input name="market" required /></label>
      <label>ID del tipo de servicio<input name="service" required /></label>
      <label>ID de la categoría de vehículo<input name="vehicle" required /></label>
      <label>Modalidad<select name="modality"><option value="home">A domicilio</option><option value="center">En centro</option></select></label>
      <Button type="submit" disabled={busy}>Cargar política</Button>
    </form>
    {policy && <form className="config-form" onSubmit={publish}>
      <label className="check-label"><input type="checkbox" checked={Boolean(terms)} disabled={busy}
        onChange={event => setTerms(event.target.checked ? (policy.rules.cancellation ?? defaults) : null)} /> Usar cargos por etapa</label>
      {terms && Object.entries(fields).map(([key, [label, , max]]) => <label key={key}>{label}
        <input type="number" min={key === 'cap_minor' ? 1 : key === 'grace_minutes' ? 5 : key === 'scheduled_window_minutes' ? 15 : 0}
          max={max} required value={terms[key]} onChange={event => {
            const value = event.target.value;
            setTerms(current => ({ ...current, [key]: value === '' ? '' : Number(value) }));
          }} />
      </label>)}
      <Button type="submit" variant="primary" disabled={busy}>Publicar política</Button>
    </form>}
    {notice.error && <Alert>{notice.error}</Alert>}
    {notice.success && <Success>{notice.success}</Success>}
  </Box>;
}

function CancellationReview() {
  const [evaluator, setEvaluator] = useState(null);
  const [notice, setNotice] = useState({});
  const [busy, setBusy] = useState(false);
  const [review, setReview] = useState(null);

  async function submit(event, operation) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true); setNotice({});
    try { await operation(form); }
    catch (error) { setNotice({ error: explain(error) }); }
    finally { setBusy(false); }
  }
  async function load(id) {
    const data = await api(`/admin/evaluators/${encodeURIComponent(id)}/cancellation-history`);
    setEvaluator({ id, ...data });
  }
  return <Box title="Revisión de cancelaciones" description="Exonera cargos justificados y revisa los últimos 30 servicios aceptados por un evaluador.">
    <form className="config-form" onSubmit={event => void submit(event, async form => {
      const id = form.get('checkout').trim();
      await api(`/admin/checkouts/${encodeURIComponent(id)}/cancellation-waiver`, { body: { reason: form.get('reason').trim() } });
      setNotice({ success: 'Exención registrada.' });
    })}>
      <label>ID de la reserva<input name="checkout" required /></label>
      <label>Motivo de exención<input name="reason" maxLength={250} required /></label>
      <Button type="submit" disabled={busy}>Exonerar cargo</Button>
    </form>
    <form className="config-form" onSubmit={event => void submit(event, form => load(form.get('evaluator').trim()))}>
      <label>ID del evaluador<input name="evaluator" required /></label>
      <Button type="submit" disabled={busy}>Consultar historial</Button>
    </form>
    {evaluator && <>
      <p>{evaluator.counted} de {evaluator.accepted} · {(100 * evaluator.rate).toFixed(1)}% · {recommendations[evaluator.recommendation]}</p>
      {evaluator.cancellations.map(row => <div key={row.request_id}>
        <p>{dateTime(row.at)} · {phases[row.phase]} · {row.review?.excused ? 'Justificada' : row.requires_review ? 'Revisión pendiente' : row.counts ? 'Computada' : 'Registrada'}</p>
        {row.reason && <p>{row.reason}</p>}
        <Button disabled={busy} onClick={() => setReview(row.request_id)}>Revisar</Button>
        {review === row.request_id && <form className="config-form" onSubmit={event => void submit(event, async form => {
          await api(`/admin/inspection-requests/${row.request_id}/cancellation-review`, {
            method: 'PUT', body: { excused: form.get('excused') === 'yes', reason: form.get('note').trim() },
          });
          await load(evaluator.id); setReview(null); setNotice({ success: 'Revisión registrada.' });
        })}>
          <label className="check-label"><input type="checkbox" name="excused" value="yes" defaultChecked={row.review?.excused} /> Justificar cancelación</label>
          <label>Motivo de revisión<input name="note" maxLength={250} required /></label>
          <Button type="submit" disabled={busy}>Guardar revisión</Button>
        </form>}
      </div>)}
    </>}
    {notice.error && <Alert>{notice.error}</Alert>}
    {notice.success && <Success>{notice.success}</Success>}
  </Box>;
}
