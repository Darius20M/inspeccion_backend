import { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { Activity, Building2, ClipboardCheck, CreditCard, LayoutDashboard, LogOut, Menu, MessageSquare, Moon, Settings2, ShieldCheck, SlidersHorizontal, Sun, Users, X } from 'lucide-react';
import { api, forgetSession, restore } from './api';
import { SignIn, validateAdmin } from './auth';
import { Avatar, Brand, Button } from './ui';
import { BookingSupport } from './support';
import { PaymentOperations } from './payments';
import { Audit, Criteria, Directory, Modules, Overview, Templates } from './views';
import './styles.css';

const items = [
  { key:'overview', label:'Panorama', title:'Panel de administración', text:'Gestiona la operación de CHEQUEALO desde un solo lugar.', icon:LayoutDashboard },
  { key:'users', label:'Usuarios', title:'Usuarios', text:'Clientes, evaluadores y administradores de CHEQUEALO.', icon:Users },
  { key:'companies', label:'Empresas', title:'Empresas', text:'Administra los registros de empresas y sus estados.', icon:Building2 },
  { key:'criteria', label:'Criterios', title:'Criterios operativos', text:'Consulta y ajusta las reglas que aplica la API.', icon:SlidersHorizontal },
  { key:'payments', label:'Pagos', title:'Operaciones de pagos', text:'Gestiona las pasarelas y revisa las liquidaciones de prueba.', icon:CreditCard },
  { key:'modules', label:'Módulos', title:'Módulos de la app', text:'Controla qué operaciones están habilitadas por rol.', icon:Settings2 },
  { key:'templates', label:'Checklists', title:'Checklists', text:'Crea y publica formularios para los informes de evaluación.', icon:ClipboardCheck },
  { key:'support', label:'Soporte', title:'Soporte al cliente', text:'Responde consultas vinculadas a evaluaciones.', icon:MessageSquare },
  { key:'audit', label:'Auditoría', title:'Auditoría', text:'Revisa el historial de cambios y actividad operativa.', icon:ShieldCheck },
];
const currentPage = () => items.find(item => '#' + item.key === window.location.hash)?.key ?? 'overview';

function App() {
  const [theme, setTheme] = useState(() => localStorage.getItem('revvy.theme') === 'light' ? 'light' : 'dark');
  const [profile, setProfile] = useState(null);
  const [ready, setReady] = useState(false);
  const [page, setPage] = useState(currentPage);
  const [nav, setNav] = useState(false);
  const [connected, setConnected] = useState(null);
  const [closing, setClosing] = useState(false);
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem('revvy.theme', theme);
  }, [theme]);
  useEffect(() => {
    let active = true;
    const track = () => { setPage(currentPage()); setNav(false); window.scrollTo(0, 0); };
    window.addEventListener('hashchange', track);
    restore().then(async () => {
      const user = validateAdmin(await api('/auth/me'));
      await api('/admin/service-types?limit=1');
      if (active) setProfile(user);
    }).catch(forgetSession).finally(() => { if (active) setReady(true); });
    const check = () => fetch('/health/ready', { cache:'no-store', signal:AbortSignal.timeout(6000) })
      .then(result => { if (active) setConnected(result.ok); }, () => { if (active) setConnected(false); });
    void check();
    const timer = setInterval(check, 45000);
    return () => { active = false; clearInterval(timer); window.removeEventListener('hashchange', track); };
  }, []);
  function changeTheme() { setTheme(value => value === 'dark' ? 'light' : 'dark'); }
  async function logout() {
    setClosing(true);
    try { await api('/auth/logout', { method:'POST' }); }
    catch { /* Clear the local session even if the API cannot be reached. */ }
    finally { forgetSession(); setProfile(null); setClosing(false); }
  }
  if (!profile) return <SignIn ready={ready} onConnected={setProfile} onTheme={changeTheme} theme={theme} />;
  const selected = items.find(item => item.key === page) ?? items[0];
  const sections = {
    overview: <Overview />, users: <Directory profile={profile} />, companies: <Directory company profile={profile} />,
    criteria: <Criteria />, payments: <PaymentOperations />, modules: <Modules />, templates: <Templates />,
    support: <BookingSupport />, audit: <Audit />,
  };
  return <div className="shell">
    {nav && <button className="sidebar-backdrop" aria-label="Cerrar navegación" onClick={() => setNav(false)} />}
    <aside className={`sidebar ${nav ? 'open' : ''}`}>
      <div className="sidebar-top"><a href="#overview" aria-label="Inicio de CHEQUEALO"><Brand theme={theme} /></a><button className="icon-button nav-close" onClick={() => setNav(false)} aria-label="Cerrar menú"><X /></button></div>
      <div className="sidebar-body"><div className="nav-label">OPERACIÓN</div>
        <nav aria-label="Navegación principal">{items.map(({key,label,icon:Icon}) => <a href={'#' + key}
          aria-current={page === key ? 'page' : undefined} key={key}><Icon size={19} /><span>{label}</span></a>)}</nav>
      </div>
      <div className="sidebar-foot">
        <div className="account"><Avatar name={profile.full_name} /><div><strong>{profile.full_name}</strong><small>Administrador</small></div></div>
        <Button aria-label="Cerrar sesión" onClick={logout} busy={closing}><LogOut size={17}/></Button>
      </div>
    </aside>
    <div className="frame">
      <header className="topbar">
        <div className="breadcrumb"><button className="icon-button nav-open" aria-label="Abrir menú" onClick={() => setNav(true)}><Menu size={22}/></button>
          <span>Administración</span><span aria-hidden="true">/</span><strong>{selected.label}</strong></div>
        <div className="top-actions">
          <span className={`connection ${connected === true ? 'online' : connected === false ? 'offline' : ''}`}><Activity size={15} /> {connected === true ? 'API operativa' : connected === false ? 'API sin conexión' : 'Comprobando API'}</span>
          <button className="icon-button theme" aria-label={theme === 'dark' ? 'Activar tema claro' : 'Activar tema oscuro'} onClick={changeTheme}>
            {theme === 'dark' ? <Sun size={20} /> : <Moon size={20} />}</button>
        </div>
      </header>
      <main className="content" key={page}>
        <div className="page-title"><h1>{selected.title}</h1><p>{selected.text}</p></div>
        {sections[page]}
      </main>
    </div>
  </div>;
}

createRoot(document.getElementById('root')).render(<App />);
