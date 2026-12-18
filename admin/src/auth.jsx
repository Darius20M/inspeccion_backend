import { useState } from 'react';
import { ArrowUpRight, Eye, EyeOff, LockKeyhole, ShieldCheck, Fingerprint } from 'lucide-react';
import { acceptTokens, api, explain, forgetSession, request, ApiError } from './api';
import { Alert, BackLink, Brand, Button } from './ui';

export function validateAdmin(profile) {
  if (!profile.roles.some(item => item.role === 'PLATFORM_ADMIN' && item.status === 'active')) {
    throw new ApiError('PLATFORM_ADMIN_REQUIRED', 403);
  }
  return profile;
}

export function SignIn({ onConnected, ready, onTheme, theme }) {
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [step, setStep] = useState('login');
  const [challenge, setChallenge] = useState(null);
  const [setup, setSetup] = useState(null);
  const [recovery, setRecovery] = useState(false);
  const [codes, setCodes] = useState([]);
  const [proof, setProof] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState('');

  async function enter(tokens) {
    acceptTokens(tokens);
    try {
      const person = validateAdmin(await api('/auth/me'));
      const access = await api('/admin/service-types?limit=1').then(() => true, (issue) => {
        if (issue.code === 'PLATFORM_TOTP_REQUIRED' && person.mfa.method !== 'totp') return false;
        throw issue;
      });
      if (!access) {
        setStep('setup');
        return;
      }
      setPassword('');
      onConnected(person);
    } catch (issue) {
      await api('/auth/logout', { method: 'POST' }).catch(() => {});
      forgetSession();
      throw issue;
    }
  }

  async function login() {
    const result = await request('/auth/login', { body: { email: email.trim(), password, client: 'web' }, token: '' });
    if (result.challenge_token) { setChallenge(result); setStep('factor'); }
    else await enter(result);
  }

  async function submit(event) {
    event.preventDefault();
    setBusy(true); setError(null); setNotice('');
    try {
      if (step === 'login') {
        await login();
      } else if (step === 'verify-email') {
        await request('/auth/email-verification/confirm', { token: '', body: { email: email.trim(), password, code: proof.trim() } });
        await login();
      } else if (step === 'factor') {
        const result = await request(recovery ? '/auth/mfa/recover' : '/auth/mfa/verify', {
          token: '', body: { challenge_token: challenge.challenge_token, [recovery ? 'recovery_code' : 'code']: proof.trim() },
        });
        await enter(result);
      } else if (step === 'setup') {
        const result = await api('/auth/mfa/setup', { body: { current_password: password, action: 'set_method', method: 'totp' } });
        setSetup(result); setPassword(''); setStep('activate');
      } else if (setup.next_action === 'verify_current_mfa') {
        const result = await api('/auth/mfa/setup/authorize', { body: {
          setup_token: setup.setup_token, [recovery ? 'recovery_code' : 'code']: proof.trim(),
        } });
        setSetup(result);
        setRecovery(false);
      } else {
        const result = await api('/auth/mfa/setup/confirm', { body: { setup_token: setup.setup_token, code: proof.trim() } });
        forgetSession(); setCodes(result.recovery_codes ?? []); setStep('recovery');
      }
      setProof('');
    } catch (issue) {
      if (step === 'login' && issue.code === 'EMAIL_NOT_VERIFIED') setStep('verify-email');
      else setError(issue);
    }
    finally { setBusy(false); }
  }

  async function back() {
    if (step === 'setup' || step === 'activate') {
      await api('/auth/logout', { method: 'POST' }).catch(() => {});
      forgetSession();
    }
    setPassword(''); setProof(''); setStep('login'); setSetup(null); setError(null); setNotice(''); setRecovery(false); setCodes([]);
  }
  async function resend() {
    setBusy(true); setError(null);
    try {
      await (step === 'verify-email'
        ? request('/auth/email-verification/resend', { body: { email: email.trim() }, token: '' })
        : request('/auth/mfa/resend', { body: { challenge_token: challenge.challenge_token }, token: '' }));
      setNotice('Código solicitado. Revisa tu correo.');
    }
    catch (issue) { setError(issue); }
    finally { setBusy(false); }
  }

  const titles = { login: 'Acceso al panel', 'verify-email': 'Verifica tu correo', factor: 'Verifica tu identidad', setup: 'Configura el autenticador',
    activate: 'Confirma el segundo factor', recovery: 'Códigos de recuperación' };
  const subtitle = step === 'login' ? 'Inicia sesión con tu cuenta de administrador.'
    : step === 'verify-email' ? 'Ingresa el código de seis dígitos enviado a ' + email.trim() + '.'
    : step === 'factor'
    ? challenge?.method === 'email' ? 'Ingresa el código que llegó a tu correo.' : 'Ingresa el código de tu aplicación de autenticación.'
    : step === 'setup' ? 'CHEQUEALO requiere un autenticador para el acceso administrativo.' : step === 'activate'
      ? setup?.provisioning_uri ? 'Añade la clave a tu autenticador y confirma el código de seis dígitos.' : 'Verifica tu método de seguridad actual.'
      : 'Guárdalos en un lugar seguro. Cada código se puede usar una sola vez.';
  return <main className="auth-page">
    <div className="auth-visual">
      <Brand />
      <div className="auth-orbit" aria-hidden="true"><i /><i /><i /><i /><div className="auth-emblem"><img src="/brand/chequealo-c.png" alt="" /></div></div>
      <div className="auth-hero"><span className="auth-kicker"><ShieldCheck size={17} /> Administración de CHEQUEALO</span><strong>Control operativo<br />en un solo lugar.</strong></div>
    </div>
    <div className="auth-main">
      <Button className="auth-theme" onClick={onTheme} aria-label="Cambiar tema">{theme === 'dark' ? 'Tema claro' : 'Tema oscuro'}</Button>
      <section className="auth-form-wrap">
        <div className="auth-lock">{step === 'login' ? <LockKeyhole size={24} /> : <Fingerprint size={25} />}</div>
        <h1>{titles[step]}</h1><p className="muted">{subtitle}</p>
        {!ready ? <p className="loading">Comprobando sesión…</p> : step === 'recovery'
          ? <><ul className="recovery-codes">{codes.map(code => <li key={code}>{code}</li>)}</ul><Button variant="primary" onClick={back}>Volver al inicio de sesión</Button></>
          : <form className="auth-form" onSubmit={submit}>
            {step === 'login' && <label>Correo electrónico<input autoComplete="username" name="email" type="email" required
              placeholder="administracion@ejemplo.com" value={email} onChange={event => setEmail(event.target.value)} /></label>}
            {(step === 'login' || step === 'setup') && <label>Contraseña<div className="password">
              <input autoComplete="current-password" required name="password" type={showPassword ? 'text' : 'password'}
                placeholder="Ingresa tu contraseña" value={password} onChange={event => setPassword(event.target.value)} />
              <button type="button" aria-label={showPassword ? 'Ocultar contraseña' : 'Mostrar contraseña'}
                onClick={() => setShowPassword(value => !value)}>{showPassword ? <EyeOff size={19} /> : <Eye size={19} />}</button>
            </div></label>}
            {setup?.provisioning_uri && step === 'activate' && <label>Clave del autenticador<input readOnly value={new URL(setup.provisioning_uri).searchParams.get('secret') || ''} /></label>}
            {(step === 'factor' || step === 'activate' || step === 'verify-email') && <label>{recovery ? 'Código de recuperación' : 'Código de verificación'}
              <input key={step + recovery} autoComplete="one-time-code" inputMode={recovery ? 'text' : 'numeric'}
                pattern={recovery ? undefined : '[0-9]{6}'} maxLength={recovery ? 160 : 6} required value={proof}
                onChange={event => setProof(event.target.value)} />
            </label>}
            {error && <Alert>{explain(error)}</Alert>}
            {notice && <p role="status">{notice}</p>}
            <Button variant="primary" busy={busy} type="submit">{step === 'login' ? 'Iniciar sesión' : step === 'setup' ? 'Configurar autenticador' : 'Verificar código'}<ArrowUpRight size={17} /></Button>
            {(step === 'factor' || (step === 'activate' && !setup?.provisioning_uri)) && <div className="auth-links">
              <button type="button" className="text-button" onClick={() => { setRecovery(value => !value); setProof(''); }}>{recovery ? 'Usar un código de verificación' : 'Usar un código de recuperación'}</button>
              {step === 'factor' && challenge?.method === 'email' && <button type="button" className="text-button" disabled={busy} onClick={resend}>Reenviar</button>}
            </div>}
            {step === 'verify-email' && <button type="button" className="text-button" disabled={busy} onClick={resend}>Reenviar código</button>}
            {step !== 'login' && <BackLink onClick={back}>Volver al inicio de sesión</BackLink>}
          </form>}
        <p className="auth-foot"><ShieldCheck size={15} /> Acceso reservado a administradores de plataforma.</p>
      </section>
    </div>
  </main>;
}
