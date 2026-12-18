let accessToken = '';
let csrfFallback = '';
let refreshing;

export class ApiError extends Error {
  constructor(code, status) { super(code); this.code = code; this.status = status; }
}

const codes = {
  INVALID_CREDENTIALS: 'Comprueba el correo y la contraseña.',
  INVALID_CODE: 'El código es incorrecto o venció.',
  INVALID_CHALLENGE: 'El paso de verificación venció. Inicia sesión de nuevo.',
  INVALID_SESSION: 'La sesión venció. Inicia sesión de nuevo.',
  EMAIL_NOT_VERIFIED: 'Verifica el correo de esta cuenta antes de entrar.',
  PLATFORM_ADMIN_REQUIRED: 'Tu cuenta necesita el rol de administrador de plataforma.',
  PLATFORM_TOTP_REQUIRED: 'Activa el autenticador para entrar al panel.',
  PRIVATE_ADMIN_GATEWAY_REQUIRED: 'Abre el panel mediante el túnel SSH para entrar con esta cuenta.',
  EVALUATOR_VERIFICATION_HTTPS_REQUIRED: 'Abre el panel por HTTPS o mediante el túnel SSH autorizado para revisar documentos.',
  EVALUATOR_DOCUMENTS_REQUIRED: 'El evaluador debe verificar su correo y enviar las cuatro imágenes antes de la aprobación.',
  EVALUATOR_DOCUMENT_UNAVAILABLE: 'No pudimos abrir el documento. Revisa la configuración de verificación.',
  ADMIN_ACCESS_REQUIREMENTS: 'La cuenta debe estar activa, con correo verificado y autenticador configurado.',
  SELF_STATUS_CHANGE_FORBIDDEN: 'Tu propio acceso se administra desde otra cuenta.',
  APP_KEY_MISSING: 'Falta configurar la clave pública de CHEQUEALO en el servidor local.',
  INVALID_APP_KEY: 'La clave de aplicación no coincide con la API configurada.',
  ORIGIN_NOT_ALLOWED: 'El origen del panel no está autorizado.',
  PAYMENT_PRIMARY_UNAVAILABLE: 'Habilita y configura la opción antes de seleccionarla como pasarela principal.',
  SETTLEMENT_APPROVAL_REQUIRED: 'Aprueba la liquidación antes de registrar su transferencia.',
  SETTLEMENT_REFERENCE_CONFLICT: 'Esta referencia ya está registrada o la liquidación ya fue pagada.',
  CANCELLATION_REFUND_REVIEW_REQUIRED: 'Consulta el estado de la captura con la pasarela antes de registrar un reembolso.',
  CANCELLATION_REASON_REQUIRED: 'Indica el motivo de la exención.',
};

export function explain(error) {
  if (error?.status === 429) return 'Demasiados intentos. Espera un momento y vuelve a probar.';
  if (error?.status === 404) return 'La operación o el registro aún no está disponible en esta API.';
  return codes[error?.code] ?? (error?.status >= 500 || !error?.status
    ? 'No se pudo conectar con la API. Comprueba el túnel y vuelve a intentar.'
    : 'La API no pudo completar la operación. Revisa los datos e inténtalo de nuevo.');
}

export async function request(path, { body, method = body === undefined ? 'GET' : 'POST', csrf, token = accessToken } = {}) {
  const headers = { Accept: 'application/json' };
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (token) headers.Authorization = 'Bearer ' + token;
  if (csrf) headers['x-csrf-token'] = csrf;
  const response = await fetch('/api/v1' + path, {
    method, body: body === undefined ? undefined : JSON.stringify(body), headers,
    credentials: 'same-origin', cache: 'no-store', signal: AbortSignal.timeout(15000),
  });
  if (response.status === 204) return null;
  const data = await response.json().catch(() => null);
  if (!response.ok) throw new ApiError(data?.code ?? data?.detail?.code ?? 'REQUEST_FAILED', response.status);
  if (data === null) throw new ApiError('INVALID_RESPONSE', 502);
  return data;
}

export function acceptTokens(tokens) {
  accessToken = tokens.access_token ?? '';
  csrfFallback = tokens.csrf_token ?? '';
}

export function forgetSession() {
  accessToken = '';
  csrfFallback = '';
}

function readCsrf() {
  const value = document.cookie.split('; ').find(part => part.startsWith('inspeccion_csrf_'));
  return value?.slice(value.indexOf('=') + 1) || csrfFallback;
}

export function restore() {
  if (!refreshing) {
    const rotate = async () => {
      const csrf = readCsrf();
      if (!csrf) throw new ApiError('INVALID_SESSION', 401);
      acceptTokens(await request('/auth/refresh', { method: 'POST', csrf, token: '' }));
    };
    refreshing = (navigator.locks ? navigator.locks.request('revvy-session', rotate) : rotate()).finally(() => { refreshing = undefined; });
  }
  return refreshing;
}

export async function api(path, options) {
  const originalToken = accessToken;
  try { return await request(path, options); }
  catch (error) {
    if (error.status !== 401 || error.code !== 'INVALID_SESSION' || !originalToken) throw error;
    if (originalToken === accessToken) await restore();
    return request(path, options);
  }
}

export function query(values) {
  return '?' + new URLSearchParams(Object.entries(values).filter(([, value]) => value !== '' && value != null)).toString();
}
