import { useEffect, useState } from 'react';
import { Banknote, Building2, ClipboardCheck, History, ScanLine, Search, Settings2, SlidersHorizontal, Users } from 'lucide-react';
import { api, explain, query } from './api';
import { EvaluatorVerificationReview } from './evaluator-verification';
import { Alert, Avatar, Badge, Box, Button, Confirm, dateTime, Empty, integer, label, Pager, Resource, TextAction, useResource } from './ui';

const activityLabels = {
  admin_access_granted: 'Acceso administrativo concedido', admin_access_revoked: 'Acceso administrativo retirado',
  inspection_template_published: 'Checklist publicado', payout_criteria_updated: 'Criterio de desembolso actualizado',
  evaluator_verification_submitted: 'Documentos de evaluador recibidos',
  company_approved: 'Empresa aprobada', evaluator_approved: 'Evaluador aprobado', login: 'Inicio de sesión',
  checkout_provider_settled: 'Liquidación simulada registrada', inspection_started: 'Inspección iniciada',
  payment_routing_updated: 'Configuración de pasarelas actualizada',
  test_payment_settlement_approved: 'Liquidación de prueba aprobada',
  test_settlement_transfer_recorded: 'Transferencia de prueba registrada',
  account_suspended: 'Cuenta suspendida', account_activated: 'Cuenta activada', logout: 'Sesión cerrada',
};
const eventLabel = action => activityLabels[action] || action.replaceAll('_', ' ').replace(/^./, char => char.toUpperCase());
const weekday = new Intl.DateTimeFormat('es-DO', { weekday: 'short', timeZone: 'UTC' });
const weekDate = value => weekday.format(new Date(value + 'T12:00:00Z'));

export function Overview() {
  const metrics = useResource('/admin/control/overview');
  const audit = useResource('/admin/control/audit?limit=5');
  const [hover, setHover] = useState(null);
  return <>
    <Resource state={metrics}>{data => <>
      <div className="metrics">
        {[[Users,'Clientes',data.customers,'Usuarios con acceso','brand-tone'],[ScanLine,'Evaluadores',data.evaluators,`${data.pending_evaluators} pendientes de revisión`,'blue'],
          [Building2,'Empresas',data.companies,`${data.pending_companies} pendientes de revisión`,'violet'],
          [ClipboardCheck,'Inspecciones',data.inspections,'Informes iniciados','amber']].map(([Icon,title,count,hint,tone]) =>
          <section className="metric" key={title}><span className={`metric-icon ${tone}`}><Icon size={20} /></span>
            <div>{title}</div><strong>{integer(count)}</strong><small>{hint}</small></section>)}
      </div>
      <div className="overview-grid">
        <Box title="Actividad de inspecciones" description="Informes iniciados por día" extra={<span className="badge">Últimos 7 días</span>}>
          <div className="chart" aria-label="Inspecciones iniciadas en los últimos siete días">
            {data.inspection_activity.map(point => {
              const max = Math.max(1, ...data.inspection_activity.map(day => day.count));
              return <div className="bar-column" key={point.date}>
                <button type="button" className="bar-track" onFocus={() => setHover(point.date)} onBlur={() => setHover(null)}
                  onPointerEnter={() => setHover(point.date)} onPointerLeave={() => setHover(null)} onClick={() => setHover(value => value === point.date ? null : point.date)}
                  aria-label={point.date + ': ' + point.count + ' inspecciones'}>
                  <span className="bar" style={{ height: Math.max(4, (point.count / max) * 100) + '%' }} />
                  {hover === point.date && <span className="chart-value">{integer(point.count)}</span>}
                </button><span>{weekDate(point.date)}</span>
              </div>;
            })}
          </div>
        </Box>
        <Box title="Pendientes de revisión" description="Prioridades de operación">
          <div className="queue">
            <a href="#users"><span className="metric-icon blue"><ScanLine size={18} /></span><span>Evaluadores<small>Solicitudes de perfil</small></span><strong>{integer(data.pending_evaluators)}</strong></a>
            <a href="#companies"><span className="metric-icon violet"><Building2 size={18} /></span><span>Empresas<small>Solicitudes de registro</small></span><strong>{integer(data.pending_companies)}</strong></a>
          </div>
        </Box>
      </div>
    </>}</Resource>
    <Box title="Actividad reciente" description="Cambios registrados en la plataforma" extra={<TextAction page="audit">Ver auditoría</TextAction>}>
      <Resource state={audit}>{data => data.items.length ? <AuditRows items={data.items} /> : <Empty>Aún no hay actividad registrada.</Empty>}</Resource>
    </Box>
  </>;
}

const size = 12;
const reviewStates = ['approved', 'rejected', 'suspended'];

export function Directory({ company = false, profile }) {
  const [text, setText] = useState('');
  const [search, setSearch] = useState('');
  const [filter, setFilter] = useState('');
  const [offset, setOffset] = useState(0);
  const [confirm, setConfirm] = useState(null);
  const [verification, setVerification] = useState(null);
  useEffect(() => {
    const timer = setTimeout(() => { setSearch(text.trim()); setOffset(0); }, 230);
    return () => clearTimeout(timer);
  }, [text]);
  const filters = company ? [['','Todas'],['pending','Pendientes'],['approved','Aprobadas'],['suspended','Suspendidas'],['rejected','Rechazadas']]
    : [['','Todos'],['evaluator','Evaluadores'],['verification','Por verificar'],['customer','Clientes'],['admin','Administradores']];
  const directory = useResource('/admin/directory/' + (company ? 'companies' : 'users') +
    query({ q: search, [company ? 'status' : 'role']: filter === 'verification' ? 'evaluator' : filter,
      verification_queue: filter === 'verification' ? true : undefined, limit: size, offset }));

  function review(event, row) {
    const selection = event.target.value;
    event.target.value = '';
    if (!selection) return;
    if (selection === 'documents') { setVerification(row); return; }
    const who = company ? row.brand_name : row.full_name;
    if (selection.startsWith('access:')) {
      const enabled = selection.endsWith('grant');
      setConfirm({ title: enabled ? 'Conceder acceso administrativo' : 'Retirar acceso administrativo',
        description: enabled ? `${who} podrá administrar CHEQUEAO. La cuenta deberá abrir una nueva sesión con su autenticador.`
          : `${who} perderá el acceso administrativo y se cerrarán sus sesiones vigentes.`,
        danger: !enabled, run: () => api('/admin/access/' + row.id, { method: 'PUT', body: { enabled } }) });
    } else if (selection.startsWith('account:')) {
      const active = selection.endsWith('enable');
      setConfirm({ title: active ? 'Activar cuenta' : 'Suspender cuenta',
        description: `Cambiarás el acceso de ${who} a la aplicación.`, danger: !active,
        run: () => api('/admin/users/' + row.id + '/status', { method: 'PATCH', body: { active } }) });
    } else {
      setConfirm({ title: `Cambiar estado a ${label(selection).toLowerCase()}`,
        description: `Se actualizará el estado de ${who}.`, danger: selection !== 'approved',
        run: () => api('/admin/' + (company ? 'companies' : 'evaluators') + '/' + row.id + '/status',
          { method: 'PATCH', body: { status: selection } }) });
    }
  }
  return <Box title={company ? 'Directorio de empresas' : 'Directorio de usuarios'}
    description={company ? 'Revisa solicitudes y gestiona el estado de cada empresa.' : 'Administra cuentas, perfiles de evaluadores y acceso administrativo.'}>
    <div className="table-tools">
      <div className="segments" aria-label="Filtrar registros">{filters.map(([key,title]) => <button key={key}
        type="button" aria-pressed={key === filter} onClick={() => { setFilter(key); setOffset(0); }}>{title}</button>)}</div>
      <label className="search"><Search size={17} /><input aria-label={company ? 'Buscar empresas' : 'Buscar usuarios'}
        placeholder={company ? 'Buscar empresa…' : 'Nombre o correo…'} value={text} onChange={event => setText(event.target.value)} /></label>
    </div>
    <Resource state={directory}>{data => <>
      {data.items.length ? <div className="table-wrap"><table><thead><tr><th>{company ? 'Empresa' : 'Usuario'}</th>
        <th>{company ? 'País' : 'Roles'}</th><th>Estado</th>{!company && <th>Seguridad</th>}<th>Acciones</th></tr></thead>
        <tbody>{data.items.map(row => {
          const name = company ? row.brand_name : row.full_name;
          const admin = !company && row.roles.includes('PLATFORM_ADMIN');
          const evaluator = !company && row.evaluator_status;
          return <tr key={row.id}>
            <td><div className="table-name"><Avatar name={name} tone={company ? 'lilac' : 'sage'} />
              <div><strong>{name}</strong><small>{company ? row.legal_name : row.email}</small></div></div></td>
            <td>{company ? row.country_code : <div className="badges">{row.roles.map(role => <Badge key={role} value={role} />)}</div>}</td>
            <td><Badge value={company ? row.status : row.active ? 'active' : 'suspended'} />
              {evaluator && <div className="cell-detail">Perfil {label(evaluator).toLowerCase()}</div>}
              {row.verification_required && evaluator === 'pending' &&
                <div className="cell-detail">{row.verification_submitted_at ? 'Documentos recibidos' : 'Faltan documentos'}</div>}</td>
            {!company && <td><span className="cell-detail">{row.totp ? 'Autenticador' : row.verified ? 'Correo verificado' : 'Sin verificar'}</span></td>}
            <td>{!company && row.id === profile.id ? <span className="cell-detail">Tu cuenta</span> :
              <select aria-label={'Acciones de ' + name} defaultValue="" onChange={event => review(event,row)}>
                <option value="">Acciones</option>
                {row.verification_submitted_at && <option value="documents">Revisar documentos</option>}
                {(company || evaluator) && reviewStates.filter(state => state !== (company ? row.status : evaluator)
                  && (!row.verification_required || state === 'suspended')).map(state => <option key={state} value={state}>{label(state)}</option>)}
                {!company && !admin && <option value={'account:' + (row.active ? 'disable' : 'enable')}>{row.active ? 'Suspender cuenta' : 'Activar cuenta'}</option>}
                {!company && <option value={'access:' + (admin ? 'revoke' : 'grant')}
                  disabled={!admin && !(row.active && row.verified && row.totp)}>{admin ? 'Retirar acceso admin' : 'Conceder acceso admin'}</option>}
              </select>}
            </td>
          </tr>;
        })}</tbody></table></div> : <Empty>No hay resultados para estos filtros.</Empty>}
      <Pager offset={offset} size={size} total={data.total} onChange={setOffset} />
    </>}</Resource>
    {confirm && <Confirm value={confirm} onClose={() => setConfirm(null)} onDone={() => { setConfirm(null); directory.reload(); }} />}
    {verification && <EvaluatorVerificationReview evaluator={verification} onClose={() => setVerification(null)}
      onDone={() => { setVerification(null); directory.reload(); }} />}
  </Box>;
}

export function Modules() {
  const state = useResource('/admin/control/modules');
  const [confirm, setConfirm] = useState(null);
  return <Resource state={state}>{items => <div className="module-grid">
    {['evaluator','customer','company'].map(role => <Box key={role} title={label(role)} extra={<Settings2 size={20} />}>
      {items.filter(item => item.role === role).map(item => <div className="module-row" key={item.key}>
        <div><strong>{item.label}</strong><p>{item.description}</p></div>
        <button type="button" role="switch" aria-checked={item.enabled} aria-label={item.label} className="toggle" onClick={() => setConfirm({
          title: (item.enabled ? 'Desactivar ' : 'Activar ') + item.label,
          description: 'El cambio aplica a este módulo para todas las cuentas de este rol.',
          danger: item.enabled, run: () => api('/admin/control/modules/' + item.key, { method: 'PUT', body: { enabled: !item.enabled } }),
        })}><i /></button>
      </div>)}
    </Box>)}
    {confirm && <Confirm value={confirm} onClose={() => setConfirm(null)} onDone={() => { setConfirm(null); state.reload(); }} />}
  </div>}</Resource>;
}

export function Criteria() {
  const state = useResource('/admin/control/criteria/payout');
  return <Resource state={state}>{value => <CriteriaForm key={JSON.stringify(value)} value={value} onSaved={state.reload} />}</Resource>;
}

function CriteriaForm({ value, onSaved }) {
  const [confirm, setConfirm] = useState(null);
  return <Box title="Desembolsos" description="Define el saldo mínimo y la antigüedad de conciliación para las liquidaciones."
    extra={<span className="metric-icon brand-tone"><Banknote size={20} /></span>}>
    <form className="config-form" onSubmit={event => {
      event.preventDefault();
      const values = new FormData(event.currentTarget);
      const next = { minimum_dop_minor: Math.round(Number(values.get('amount')) * 100), reconciliation_age_days: Number(values.get('days')) };
      setConfirm({ title: 'Guardar criterio de desembolso', description: 'Los retiros del evaluador y las liquidaciones simuladas usarán estos límites.',
        run: () => api('/admin/control/criteria/payout', { method: 'PUT', body: next }) });
    }}>
      <div className="criteria-scope"><span>Módulo</span><Badge value="Pagos · Retiros y liquidaciones simuladas" /></div>
      <div className="form-grid">
        <label>Mínimo de liquidación (DOP)<input name="amount" type="number" min="0" max="1000000" step=".01" defaultValue={value.minimum_dop_minor / 100} required /></label>
        <label>Días desde la conciliación<input name="days" type="number" min="0" max="90" step="1" defaultValue={value.reconciliation_age_days} required /></label>
      </div>
      <div className="actions"><Button variant="primary" type="submit"><SlidersHorizontal size={17} /> Guardar criterio</Button></div>
    </form>
    {confirm && <Confirm value={confirm} onClose={() => setConfirm(null)} onDone={() => { setConfirm(null); onSaved(); }} />}
  </Box>;
}

function AuditRows({ items }) {
  return <div className="table-wrap"><table><thead><tr><th>Evento</th><th>Responsable</th><th>Fecha</th></tr></thead>
    <tbody>{items.map(event => <tr key={event.id}><td><span className="inline"><History size={16} />{eventLabel(event.action)}</span></td>
      <td>{event.actor || 'Sistema'}</td><td>{dateTime(event.occurred_at)}</td></tr>)}</tbody></table></div>;
}

export function Audit() {
  const [offset, setOffset] = useState(0);
  const state = useResource('/admin/control/audit' + query({ offset, limit: size }));
  return <Box title="Registro de auditoría" description="Consulta quién realizó cada cambio y cuándo ocurrió.">
    <Resource state={state}>{data => <>{data.items.length ? <AuditRows items={data.items} /> : <Empty>No hay eventos para mostrar.</Empty>}
      <Pager offset={offset} size={size} hasMore={data.has_more} onChange={setOffset} /></>}</Resource>
  </Box>;
}

export function Templates() {
  const services = useResource('/admin/service-types?limit=100');
  const [serviceId, setServiceId] = useState('');
  return <Box title="Plantillas de inspección" description="Gestiona los puntos del informe que llena el evaluador.">
    <Resource state={services}>{items => items.length ? <TemplateService key={serviceId || items[0].id}
      items={items} serviceId={serviceId || items[0].id} onService={setServiceId} /> : <Empty>El catálogo todavía no tiene servicios.</Empty>}</Resource>
  </Box>;
}

function TemplateService({ items, serviceId, onService }) {
  const state = useResource('/admin/service-types/' + serviceId + '/inspection-templates?limit=20');
  const [editing, setEditing] = useState(false);
  const [confirm, setConfirm] = useState(null);
  return <div className="config-form">
    <label>Tipo de servicio<select value={serviceId} onChange={event => onService(event.target.value)}>
      {items.map(service => <option key={service.id} value={service.id}>{service.name}</option>)}
    </select></label>
    <Resource state={state}>{versions => <>
      <div className="template-list">{versions.map(item => <div className="module-row" key={item.id}>
        <div><strong>{item.title}</strong><p>{item.fields.length} puntos · {item.required_photos} fotos requeridas</p></div>
        <Badge value={'Versión ' + item.version} />
      </div>)}</div>
      {!versions.length && <Empty>Este servicio todavía no tiene un checklist.</Empty>}
      {editing ? <TemplateEditor initial={versions[0]} onCancel={() => setEditing(false)} onConfirm={body => setConfirm({
        title: 'Publicar plantilla', description: 'Las inspecciones nuevas de este servicio usarán esta versión.',
        run: () => api('/admin/service-types/' + serviceId + '/inspection-templates', { body }),
      })} /> : <Button variant="primary" onClick={() => setEditing(true)}><ClipboardCheck size={17} />{versions.length ? 'Editar nueva versión' : 'Crear checklist'}</Button>}
    </>}</Resource>
    {confirm && <Confirm value={confirm} onClose={() => setConfirm(null)} onDone={() => { setConfirm(null); setEditing(false); state.reload(); }} />}
  </div>;
}

const twinSystems = {engine:'Motor',steering:'Dirección y suspensión',transmission:'Transmisión',interior:'Interior',
  safety:'Seguridad',electrical:'Eléctrico',body:'Carrocería',general:'General'};
function TemplateEditor({ initial, onCancel, onConfirm }) {
  const [fields, setFields] = useState(initial?.fields || [{ key: 'frenos', label: 'Frenos', kind: 'check', required: true }]);
  const [error, setError] = useState('');
  function update(index, values) { setFields(current => current.map((item, i) => i === index ? { ...item, ...values } : item)); }
  return <form className="config-form editor" onSubmit={event => {
    event.preventDefault();
    if (new Set(fields.map(item => item.key)).size !== fields.length) { setError('Las claves de los puntos deben ser únicas.'); return; }
    if(fields.some(f=>!f.system || !f.zones?.length)) {setError('Asigna un sistema y al menos una zona a cada punto.'); return;}
    const form = new FormData(event.currentTarget);
    onConfirm({ title: form.get('title'), required_photos: Number(form.get('photos')), fields });
  }}>
    <div className="form-grid"><label>Título<input name="title" defaultValue={initial?.title || ''} required maxLength="120" /></label>
      <label>Fotos requeridas<input name="photos" type="number" min="0" max="20" defaultValue={initial?.required_photos ?? 0} required /></label></div>
    <section aria-label="Vista previa del gemelo"><strong>Gemelo 3D · {fields.length} puntos</strong>
      <p>{Object.entries(twinSystems).map(([id,name])=>[name,fields.filter(f=>f.system===id).length])
        .filter(([,n])=>n).map(([name,n])=>name+' ('+n+')').join(' · ')}</p>
      {fields.some(f=>!f.system) && <p>Faltan asignaciones. Usa General para puntos sin ubicación física.</p>}
    </section>
    {fields.map((item, index) => <div className="template-field" key={index}>
      <label>Punto<input value={item.label} required maxLength="120" onChange={event => update(index,{ label:event.target.value })} /></label>
      <label>Clave<input value={item.key} required pattern="[a-z][a-z0-9_]{0,39}" onChange={event => update(index,{ key:event.target.value })} /></label>
      <label>Tipo<select value={item.kind} onChange={event => update(index,{kind:event.target.value})}>
        <option value="check">Estado</option><option value="text">Texto</option><option value="integer">Número</option></select></label>
      <label className="check-label"><input type="checkbox" checked={item.required} onChange={event => update(index,{required:event.target.checked})} /> Obligatorio</label>
      <label>Sistema<select value={item.system || ''} required onChange={event=>update(index,{system:event.target.value,zones:[event.target.value]})}>
        <option value="">Asignar…</option>{Object.entries(twinSystems).map(([id,name])=><option key={id} value={id}>{name}</option>)}
      </select></label>
      <details style={{gridColumn:'1 / -1'}}><summary>Zonas visibles · {item.zones?.map(k=>twinSystems[k]).join(', ') || 'Sin asignar'}</summary>
        {Object.entries(twinSystems).map(([id,name])=><label key={id} className="check-label">
          <input type="checkbox" checked={item.zones?.includes(id) || false} onChange={event=>update(index,
            {zones:event.target.checked?[...(item.zones||[]),id]:(item.zones||[]).filter(k=>k!==id)})}/>{name}</label>)}
      </details>
      <Button type="button" disabled={fields.length <= 1} onClick={() => setFields(current => current.filter((_,i) => i !== index))}>Quitar</Button>
    </div>)}
    {error && <Alert>{error}</Alert>}
    <div className="actions"><Button type="button" disabled={fields.length >= 48} onClick={() => setFields(current => [...current,{ key:'',label:'',kind:'check',required:true }])}>Agregar punto</Button>
      <Button type="button" onClick={onCancel}>Volver</Button><Button variant="primary" type="submit">Publicar</Button></div>
  </form>;
}
