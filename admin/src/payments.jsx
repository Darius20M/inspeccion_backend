import { useRef, useEffect, useState } from 'react';
import { CreditCard, X } from 'lucide-react';
import { api, explain, query } from './api';
import { CancellationOperations } from './cancellations';
import { Alert, Badge, Box, Button, Confirm, dateTime, Empty, Pager, Resource, Success, useResource } from './ui';

const SIMULATED = 'simulated';
const DLOCAL = 'dlocal_go_sandbox';
const PAYPAL = 'paypal_sandbox';
const SETTLEMENTS = '/admin/test-payment-settlements';
const pageSize = 12;

export function PaymentOperations() {
  const routing = useResource('/admin/payment-routing');
  return <>
    <Resource state={routing}>{value => <RoutingForm key={JSON.stringify(value)} value={value} onSaved={routing.reload} />}</Resource>
    <Settlements />
    <CancellationOperations />
  </>;
}

function RoutingForm({ value, onSaved }) {
  const [primary, setPrimary] = useState(value.primary_card);
  const [dlocal, setDlocal] = useState(value.configured[DLOCAL] && value.dlocal_go_enabled);
  const [paypal, setPaypal] = useState(value.configured[PAYPAL] && value.paypal_enabled);
  const [confirm, setConfirm] = useState(false);
  const canSave = value.configured[primary] && (primary !== DLOCAL || dlocal);
  const changed = primary !== value.primary_card || dlocal !== (value.configured[DLOCAL] && value.dlocal_go_enabled) ||
    paypal !== (value.configured[PAYPAL] && value.paypal_enabled);

  return <Box title="Pasarelas de pago" description="Selecciona qué métodos ofrecer para las nuevas evaluaciones."
    extra={<span className="metric-icon brand-tone"><CreditCard size={20} /></span>}>
    {!value.configured[SIMULATED] && !value.configured[DLOCAL] && !value.configured[PAYPAL] ?
      <Empty>Este entorno no tiene métodos de prueba configurados.</Empty> :
      <form className="config-form" onSubmit={event => { event.preventDefault(); if (canSave && changed) setConfirm(true); }}>
        <label>Pasarela principal para tarjetas
          <select value={primary} onChange={event => setPrimary(event.target.value)}>
            <option value={SIMULATED} disabled={!value.configured[SIMULATED]}>Simulador de CHEQUEALO</option>
            <option value={DLOCAL} disabled={!value.configured[DLOCAL] || !dlocal}>dLocal Go Sandbox</option>
          </select>
        </label>
        <label className="check-label"><input type="checkbox" checked={dlocal} disabled={!value.configured[DLOCAL]}
          onChange={event => setDlocal(event.target.checked)} /> {value.configured[DLOCAL] ? 'Ofrecer dLocal Go Sandbox' : 'dLocal Go Sandbox sin configurar'}</label>
        <label className="check-label"><input type="checkbox" checked={paypal} disabled={!value.configured[PAYPAL]}
          onChange={event => setPaypal(event.target.checked)} /> {value.configured[PAYPAL] ? 'Ofrecer PayPal Sandbox' : 'PayPal Sandbox sin configurar'}</label>
        {!canSave && value.configured[SIMULATED] && <Alert>Elige una pasarela principal habilitada.</Alert>}
        <Button type="submit" variant="primary" disabled={!canSave || !changed}>Guardar configuración</Button>
      </form>}
    {confirm && <Confirm value={{ title: 'Actualizar pasarelas', description: 'El cambio se aplicará a pagos nuevos. Cada orden abierta conserva su pasarela.',
      run: () => api('/admin/payment-routing', { method: 'PUT', body: { primary_card: primary,
        dlocal_go_enabled: value.configured[DLOCAL] ? dlocal : value.dlocal_go_enabled,
        paypal_enabled: value.configured[PAYPAL] ? paypal : value.paypal_enabled } }) }}
      onClose={() => setConfirm(false)} onDone={() => { setConfirm(false); onSaved(); }} />}
  </Box>;
}

function Settlements() {
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState(null);
  const [saved, setSaved] = useState('');
  const state = useResource(SETTLEMENTS + query({ limit: pageSize + 1, offset }));
  function done(message) { setSelected(null); setSaved(message); state.reload(); }

  return <Box title="Liquidaciones de prueba" description="Aprueba el importe del evaluador y registra una referencia de transferencia ficticia.">
    {saved && <Success>{saved}</Success>}
    {state.error?.status === 404 ? <Empty>Las liquidaciones de prueba se habilitan en entornos de desarrollo y QA.</Empty> :
      <Resource state={state}>{rows => <>
        {rows.length ? <div className="table-wrap"><table>
          <thead><tr><th>Beneficiario</th><th>Importe</th><th>Estado</th><th>Acción</th></tr></thead>
          <tbody>{rows.slice(0, pageSize).map(row => <tr key={row.checkout_id}>
            <td><div className="table-name"><div><strong>{row.provider_name}</strong>
              <small>{dateTime(row.created_at)} · {row.checkout_id.slice(0, 8)}</small></div></div></td>
            <td>{formatMoney(row)}</td>
            <td><Badge value={row.status === 'paid' ? 'active' : row.status} labelText={row.status === 'paid' ? 'Transferencia registrada' : undefined} />
              {row.reference && <div className="cell-detail">{row.reference}</div>}</td>
            <td>{row.status !== 'paid' && <Button type="button" onClick={() => { setSaved(''); setSelected(row); }}>
              {row.status === 'pending' ? 'Aprobar' : 'Registrar transferencia'}</Button>}</td>
          </tr>)}</tbody>
        </table></div> : <Empty>Aún no hay evaluaciones Sandbox capturadas para liquidar.</Empty>}
        {(offset > 0 || rows.length > pageSize) && <Pager offset={offset} size={pageSize} hasMore={rows.length > pageSize} onChange={setOffset} />}
      </>}</Resource>}
    {selected?.status === 'pending' && <Confirm value={{ title: 'Aprobar liquidación de prueba',
      description: `${formatMoney(selected)} para ${selected.provider_name}. Aprueba el importe antes de registrar la transferencia ficticia.`,
      label: 'Aprobar liquidación', run: () => api(`${SETTLEMENTS}/${selected.checkout_id}/approve`, { method: 'POST' }) }}
      onClose={() => setSelected(null)} onDone={() => done('Liquidación de prueba aprobada.')} />}
    {selected?.status === 'approved' && <TransferDialog row={selected} onClose={() => setSelected(null)}
      onDone={() => done('Transferencia de prueba registrada.')} />}
  </Box>;
}

function formatMoney(row) {
  return new Intl.NumberFormat('es-DO', { style: 'currency', currency: row.currency }).format(row.amount_minor / 100);
}

function TransferDialog({ row, onClose, onDone }) {
  const dialog = useRef(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  async function submit(event) {
    event.preventDefault();
    const reference = new FormData(event.currentTarget).get('reference').trim();
    if (reference.length < 4) { setError('Escribe una referencia de al menos cuatro caracteres.'); return; }
    setBusy(true);
    setError(null);
    try {
      await api(`${SETTLEMENTS}/${row.checkout_id}/record-transfer`, { body: { reference } });
      onDone();
    } catch (issue) {
      setError(explain(issue));
      setBusy(false);
    }
  }
  return <dialog ref={dialog} className="dialog" aria-labelledby="transfer-title"
    onCancel={event => { event.preventDefault(); if (!busy) onClose(); }}>
    <div className="dialog-head"><h2 id="transfer-title">Registrar transferencia de prueba</h2>
      <Button aria-label="Cerrar" disabled={busy} onClick={onClose}><X size={19} /></Button></div>
    <p>{formatMoney(row)} · {row.provider_name}</p>
    <form className="config-form" onSubmit={submit}>
      <label>Referencia ficticia<input name="reference" required minLength={4} maxLength={100} autoComplete="off" disabled={busy} /></label>
      {error && <Alert>{error}</Alert>}
      <div className="actions"><Button type="button" disabled={busy} onClick={onClose}>Volver</Button>
        <Button type="submit" variant="primary" busy={busy}>Registrar</Button></div>
    </form>
  </dialog>;
}
