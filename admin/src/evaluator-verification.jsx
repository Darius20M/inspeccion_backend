import { useEffect, useRef, useState } from 'react';
import { X } from 'lucide-react';
import { api, explain } from './api';
import { Alert, Badge, Button, dateTime, Resource, useResource } from './ui';

const documents = [
  ['id_front', 'Frente de la cédula'],
  ['id_back', 'Reverso de la cédula'],
  ['driver_license', 'Licencia de conducir'],
  ['selfie', 'Foto del rostro'],
];

export function EvaluatorVerificationReview({ evaluator, onClose, onDone }) {
  const [selected, setSelected] = useState(documents[0][0]);
  const [decision, setDecision] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const dialog = useRef(null);
  const path = '/admin/evaluators/' + evaluator.id;
  const verification = useResource(path + '/verification');
  const image = useResource(verification.data?.documents.includes(selected)
    ? path + '/verification/documents/' + selected : null);
  const title = documents.find(([id]) => id === selected)[1];

  useEffect(() => { dialog.current?.showModal(); }, []);

  async function commit() {
    setBusy(true);
    setError(null);
    try {
      await api(path + '/status', { method: 'PATCH', body: { status: decision } });
      onDone();
    } catch (issue) {
      setError(issue);
      setBusy(false);
    }
  }

  return <dialog ref={dialog} className="dialog verification-review" aria-labelledby="verification-title"
    onCancel={event => { event.preventDefault(); if (!busy) onClose(); }}>
    <div className="dialog-head">
      <h2 id="verification-title">Verificación de identidad</h2>
      <Button aria-label="Cerrar" disabled={busy} onClick={onClose}><X size={19} /></Button>
    </div>
    <div className="verification-summary">
      <strong>{evaluator.full_name}</strong>
      <span>{evaluator.email}{evaluator.phone && ' · ' + evaluator.phone}</span>
    </div>
    <Resource state={verification}>{review => <>
      <div className="verification-summary"><Badge value={review.status} /><span>Enviada {dateTime(review.submitted_at)}</span></div>
      <div className="segments verification-tabs" aria-label="Documentos de identidad">
        {documents.map(([id, label]) => <button key={id} type="button" aria-pressed={id === selected}
          onClick={() => setSelected(id)}>{label}</button>)}
      </div>
      <Resource state={image}>{data => <img className="verification-image" src={'data:image/jpeg;base64,' + data.image} alt={title} />}</Resource>
      {review.status !== 'approved' && (decision ? <>
        <p>{decision === 'approved' ? 'El evaluador podrá acceder a su espacio de trabajo.'
          : 'El evaluador podrá corregir las fotos y enviar una nueva revisión.'}</p>
        {error && <Alert>{explain(error)}</Alert>}
        <div className="actions"><Button disabled={busy} onClick={() => { setDecision(null); setError(null); }}>Volver</Button>
          <Button busy={busy} variant={decision === 'approved' ? 'primary' : 'danger'} onClick={commit}>Confirmar</Button></div>
      </> : <div className="actions">
        <Button variant="danger" onClick={() => setDecision('rejected')}>Pedir correcciones</Button>
        <Button variant="primary" disabled={review.documents.length !== documents.length || !evaluator.verified}
          onClick={() => setDecision('approved')}>Aprobar evaluador</Button>
      </div>)}
    </>}</Resource>
  </dialog>;
}
