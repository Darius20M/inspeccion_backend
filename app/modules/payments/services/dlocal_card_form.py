import json

from fastapi.responses import HTMLResponse

from app.modules.payments.services.card_issuers import DOMINICAN_ISSUER_ALIASES

SDK = "https://checkout-sbx.dlocalgo.com/js/dgo-smartfields-savecard-bundled.js"

PAGE = """<!doctype html>
<html lang="es" data-theme="THEME">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no, viewport-fit=cover">
<title>Agregar tarjeta · CHEQUEAO</title>
<style nonce="NONCE">
  :root { color-scheme: light; --surface:#fff; --ink:#181a1f; --muted:#575a64; --line:#e2e3e8; --subtle:#f8f8fa; }
  [data-theme=dark] { color-scheme: dark; --surface:#191a1e; --ink:#fff; --muted:#c4c6ce; --line:#41444f; --subtle:#262830; }
  * { box-sizing:border-box; }
  html { -webkit-text-size-adjust:100%; touch-action:manipulation; }
  body { margin:0; background:var(--surface); color:var(--ink); font:16px/1.4 system-ui,sans-serif; }
  main { max-width:520px; padding:22px 20px 24px; margin:auto; }
  header { display:flex; align-items:center; gap:12px; margin:0 0 22px; }
  .mark { width:42px; height:42px; display:grid; place-items:center; border-radius:14px; background:#ffd43b; color:#181a1f; }
  h1 { margin:0; font-size:20px; font-weight:650; letter-spacing:-.035em; }
  form, label { display:grid; gap:8px; } form { gap:15px; }
  label, .field-label { font-size:14px; font-weight:650; }
  input, select, .secure-field { width:100%; min-width:0; min-height:48px; border:1px solid var(--line); border-radius:15px; padding:12px; color:var(--ink); background:var(--subtle); font:16px/1.25 system-ui,sans-serif; }
  input:focus, select:focus, .secure-field:focus-within { outline:2px solid #b58413; outline-offset:1px; }
  .secure-field { margin-top:8px; height:48px; padding:0 12px; display:flex; align-items:center; background:var(--surface); overflow:hidden; }
  .secure-field iframe { display:block; width:100% !important; max-width:100%; height:40px !important; border:0; }
  .stack { display:grid; gap:15px; }
  .row { display:grid; grid-template-columns:minmax(0,1fr); gap:15px; }
  @media (min-width:480px) { .row { grid-template-columns:minmax(0,1fr) minmax(0,1fr); gap:10px; } }
  .note { color:var(--muted); font-size:14px; line-height:1.5; margin:0; }
  button { min-height:48px; border:0; border-radius:25px; background:#ffd43b; color:#181a1f; font:650 16px system-ui,sans-serif; cursor:pointer; }
  button:disabled { opacity:.56; cursor:default; }
  [role=alert] { margin:0; font-size:14px; color:#a62c20; } [data-theme=dark] [role=alert] { color:#ffada5; }
</style>
<main>
  <header><span class="mark" aria-hidden="true">▰</span><h1>Datos de la tarjeta</h1></header>
  <form id="save">
    <label>País del titular<select id="country" name="country"><option value="DO">República Dominicana</option><option value="UY">Uruguay</option></select></label>
    <div><span class="field-label" id="number-label">Número de tarjeta</span><div id="card-number" class="secure-field" aria-labelledby="number-label"></div></div>
    <div class="stack">
      <div><span class="field-label" id="expiry-label">Vencimiento</span><div id="card-expiry" class="secure-field" aria-labelledby="expiry-label"></div></div>
      <div><span class="field-label" id="cvv-label">Código de seguridad</span><div id="card-cvv" class="secure-field" aria-labelledby="cvv-label"></div></div>
    </div>
    <div class="row">
      <label>Nombre<input name="cardholder_first_name" maxlength="128" autocomplete="given-name" inputmode="text" required></label>
      <label>Apellido<input name="cardholder_last_name" maxlength="128" autocomplete="family-name" inputmode="text" required></label>
    </div>
    <div class="row">
      <label>Documento<select id="document-type" name="cardholder_document_type"></select></label>
      <label>Número de documento<input name="cardholder_document" maxlength="30" autocomplete="off" inputmode="numeric" required></label>
    </div>
    <label>Correo del titular<input name="cardholder_email" type="email" maxlength="255" autocomplete="email" required></label>
    <p class="note">Guardarla te permite seleccionarla al reservar. Agregar una tarjeta no genera un cobro.</p>
    <p id="error" role="alert" hidden></p>
    <button disabled id="submit">Cargando formulario…</button>
  </form>
</main>
<script nonce="NONCE" src="SDK"></script>
<script nonce="NONCE">
const config = CONFIG;
const form = document.getElementById('save');
const button = document.getElementById('submit');
const alert = document.getElementById('error');
const setupCode = location.hash.slice(1);
const country = document.getElementById('country');
const documents = document.getElementById('document-type');
country.value = config.country;
const types = config.country === 'DO' ? [['CIE', 'Cédula'], ['RNC', 'RNC']] : [['CI', 'Cédula']];
for (const [value, label] of types) documents.add(new Option(label, value));
country.addEventListener('change', () => {
  const target = new URL(location.href);
  target.searchParams.set('country', country.value);
  location.replace(target.href);
});
let numberField;
let cardAppearance;
let numberComplete = false;
function identifyIssuer(metadata) {
  if (metadata?.country !== 'DO' || typeof metadata.issuer !== 'string') return;
  const name = metadata.issuer.normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').toLowerCase()
    .replace(/[^a-z]+/g, ' ').trim().replace(/ (?:s a|sa)$/, '')
    .replace(/ banco de servicios multiples$/, '');
  if (!Object.hasOwn(config.issuerAliases, name)) return;
  const issuer = config.issuerAliases[name];
  const category = typeof metadata.category === 'string' ? metadata.category.trim().toUpperCase() : undefined;
  const cardTier = issuer === 'banreservas' && category === 'GOLD' ? 'gold' : undefined;
  return {issuer, card_tier:cardTier};
}
function showError(message) {
  alert.textContent = message;
  alert.hidden = false;
}
async function load() {
  if (!/^[A-Za-z0-9_-]{43}$/.test(setupCode)) {
    showError('Abre el formulario desde Agregar tarjeta en CHEQUEAO.');
    button.textContent = 'Formulario no disponible';
    return;
  }
  try {
    const sdk = window.dlocalGoSaveCard;
    await sdk.initialize(config.key, config.country);
    sdk.onCardBinChange?.(metadata => { cardAppearance = identifyIssuer(metadata); });
    const fields = sdk.fields();
    const style = {base:{
      fontSize:'16px', lineHeight:'25px', color:config.ink, '::placeholder':{color:config.muted}, iconColor:config.muted,
    }};
    numberField = fields.create('pan', {style, placeholder:'1234 1234 1234 1234'});
    numberField.on('brand', () => { cardAppearance = undefined; });
    numberField.on('change', ({empty, complete}) => {
      if (empty || (numberComplete && !complete)) cardAppearance = undefined;
      numberComplete = complete;
    });
    numberField.mount(document.getElementById('card-number'));
    fields.create('expiration', {style, placeholder:'MM/AA'}).mount(document.getElementById('card-expiry'));
    fields.create('cvv', {style, placeholder:'CVV'}).mount(document.getElementById('card-cvv'));
    button.disabled = false;
    button.textContent = 'Guardar tarjeta';
  } catch {
    showError('No pudimos abrir el formulario seguro. Vuelve a intentarlo en unos momentos.');
    button.textContent = 'Formulario no disponible';
  }
}
form.addEventListener('submit', async event => {
  event.preventDefault();
  if (!numberField || button.disabled) return;
  button.disabled = true;
  button.textContent = 'Guardando…';
  alert.hidden = true;
  const data = Object.fromEntries(new FormData(form));
  data.cardholder_document = data.cardholder_document.replace(/[-\\s]/g, '');
  const appearance = cardAppearance;
  try {
    const name = `${data.cardholder_first_name.trim()} ${data.cardholder_last_name.trim()}`;
    const {token} = await window.dlocalGoSaveCard.createCardToken(numberField, {name});
    const response = await fetch(location.pathname, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({...data, token, ...appearance, setup_code:setupCode})});
    if (!response.ok) {
      const issue = await response.json().catch(() => null);
      const code = issue?.detail?.code ?? issue?.code;
      if (response.status === 404) showError('Esta sesión venció. Abre Agregar tarjeta de nuevo.');
      else if (code === 'CARD_DOCUMENT_INVALID') showError('El formulario seguro rechazó el documento del titular. Revisa el tipo y el número.');
      else showError('No pudimos guardar la tarjeta. Revisa los datos e inténtalo de nuevo.');
      return;
    }
    const {id} = await response.json();
    form.hidden = true;
    form.style.display = 'none';
    document.querySelector('h1').textContent = 'Tarjeta guardada';
    const message = JSON.stringify({kind:'chequeao-card-added', id});
    if (window.ReactNativeWebView) window.ReactNativeWebView.postMessage(message);
    else if (window.parent !== window && config.webOrigin) window.parent.postMessage(message, config.webOrigin);
  } catch {
    showError('Revisa los datos de la tarjeta y vuelve a intentarlo.');
  } finally {
    button.disabled = false;
    button.textContent = 'Guardar tarjeta';
  }
});
void load();
</script>
</html>"""


def render(nonce: str, key: str, theme: str, origin: str | None, country: str) -> HTMLResponse:
    dark = theme == "dark"
    config = {"key": key, "webOrigin": origin, "country": country, "ink": "#fff" if dark else "#181a1f",
              "muted": "#c4c6ce" if dark else "#575a64",
              "issuerAliases": {alias: issuer for issuer, aliases in DOMINICAN_ISSUER_ALIASES.items() for alias in aliases}}
    html = (PAGE.replace("NONCE", nonce).replace("THEME", theme).replace('src="SDK"', f'src="{SDK}"')
            .replace("const config = CONFIG;",
                    "const config = " + json.dumps(config).replace("<", "\\u003c") + ";"))
    domains = "https://*.dlocalgo.com https://*.dlocal.com"
    frame_ancestors = origin or "'none'"
    return HTMLResponse(html, headers={
        "Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": f"default-src 'none'; script-src 'nonce-{nonce}' {domains}; "
        f"style-src 'nonce-{nonce}'; style-src-attr 'unsafe-inline'; connect-src 'self' {domains}; "
        f"frame-src {domains}; img-src {domains} data:; font-src {domains}; "
        f"frame-ancestors {frame_ancestors}; base-uri 'none'; form-action 'self'",
    })
