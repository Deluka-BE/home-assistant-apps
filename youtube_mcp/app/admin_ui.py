"""Local styles and progressive tab navigation for the Ingress admin panel."""

REFERRER_POLICY = "strict-origin"

STYLES = """
:root {
  color-scheme: light;
  --canvas: #F3F6FA;
  --surface: #FFFFFF;
  --text: #14243B;
  --muted: #52647B;
  --accent: #1A509B;
  --border: #DCE5EF;
  --active-bg: #E7F5EF;
  --active-text: #146649;
  font: 16px/1.5 Inter, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  color: var(--text);
  background: var(--canvas);
}
*, *::before, *::after { box-sizing: border-box; }
[hidden] { display: none !important; }
body { margin: 0; overflow-wrap: anywhere; }
h1, h2, h3, p { margin: 0; }
h1 { font-size: 1.25rem; font-weight: 750; }
h2 { font-size: 1.125rem; line-height: 1.35; }
h3 { font-size: 1rem; }
p, label { color: var(--muted); }
a { color: var(--accent); text-underline-offset: .2em; }
:focus-visible { outline: 3px solid var(--accent); outline-offset: 3px; }
.topbar { background: var(--surface); border-bottom: 1px solid var(--border); }
.topbar-inner, .workspace { max-width: 1144px; width: calc(100% - 40px); margin-inline: auto; }
.topbar-inner { display: flex; justify-content: space-between; align-items: center; gap: 20px; min-height: 72px; }
.brand { display: flex; align-items: center; gap: 10px; white-space: nowrap; }
.brand svg { color: var(--accent); width: 30px; height: 30px; flex: none; }
.admin-nav, [role="tablist"] { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
[role="tab"] { background: transparent; color: var(--muted); border-color: transparent; }
[role="tab"][aria-selected="true"] { color: var(--accent); background: #EAF1FA; border-color: var(--border); }
.logout button, .secondary button, .button-link {
  color: var(--accent); background: var(--surface); border: 1px solid var(--border);
}
.button-link { display: inline-flex; align-items: center; border-radius: 9px; padding: 7px 12px; text-decoration: none; font-weight: 650; }
.workspace { padding-block: 28px 40px; }
.page-title { font-size: clamp(1.45rem, 3vw, 1.85rem); margin-bottom: 16px; }
.columns { display: grid; grid-template-columns: minmax(0, 720px) minmax(0, 404px); gap: 20px; align-items: start; }
.stack { display: grid; gap: 20px; min-width: 0; }
.card {
  display: grid; gap: 14px; min-width: 0; background: var(--surface);
  border: 1px solid var(--border); border-radius: 16px; padding: 24px;
}
.workspace:has(> .single) { min-height: calc(100dvh - 73px); display: grid; place-items: center; }
.single { width: 100%; max-width: 540px; }
.diagnosis > summary { cursor: pointer; font-weight: 700; }
.diagnosis[open] > summary { margin-bottom: 12px; }
.account-list { display: grid; gap: 12px; }
.account-list > section { display: grid; gap: 10px; border: 1px solid var(--border); border-radius: 12px; padding: 15px; }
.account-list > section h2 { font-size: 1rem; }
.pill { display: inline-flex; justify-self: start; align-items: center; width: fit-content; padding: 3px 9px;
  border-radius: 999px; background: var(--canvas); color: var(--muted); font-size: .8125rem; font-weight: 650; }
.pill.active { background: var(--active-bg); color: var(--active-text); }
.channel { color: var(--text); }
.channel code { color: var(--muted); }
.two-up { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.connector-fields > p:first-child { grid-column: 1 / -1; }
.status-row, .card-heading { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; }
.card-heading { align-items: baseline; }
.metric { display: grid; gap: 7px; }
.metric + .metric { padding-top: 12px; border-top: 1px solid var(--border); }
progress { width: 100%; height: 9px; border: 0; border-radius: 999px; overflow: hidden; color: var(--accent);
  background: var(--canvas); appearance: none; }
progress::-webkit-progress-bar { background: var(--canvas); }
progress::-webkit-progress-value { background: var(--accent); }
progress::-moz-progress-bar { background: var(--accent); }
.reset-zone { font-size: .875rem; }
.step-list { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; margin: 0; padding: 0;
  list-style: none; }
.step-list li { padding: 9px 11px; border: 1px solid var(--border); border-radius: 9px; color: var(--muted); }
.step-list li[aria-current="step"] { border-color: var(--accent); color: var(--accent); background: #EAF1FA; font-weight: 650; }
.step-number { margin-right: .4em; font-weight: 700; }
.wizard { margin-bottom: 20px; }
.feedback { margin-bottom: 16px; }
[role=alert] { color: #962A24; }
form { display: flex; flex-wrap: wrap; align-items: end; gap: 9px; min-width: 0; }
.card label { display: grid; gap: 4px; }
.card label:has(input[type="checkbox"]) { display: inline-flex; align-items: center; gap: 7px; }
input, select, textarea, button { font: inherit; max-width: 100%; min-width: 0; }
input:not([type="checkbox"]), select, textarea {
  border-radius: 8px; border: 1px solid var(--border); color: var(--text); background: var(--surface); padding: 7px 10px;
}
input[readonly] { width: 100%; background: #F8FAFC; }
input[type="file"] { width: min(100%, 20rem); }
input[type="checkbox"] { accent-color: var(--accent); }
button { cursor: pointer; border: 1px solid transparent; border-radius: 9px; padding: 7px 12px;
  background: var(--accent); color: var(--surface); font-weight: 650; }
pre { margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; font-size: .875rem; }
code { font-size: .875em; }
@media (max-width: 960px) {
  .columns { grid-template-columns: 1fr; }
  .topbar-inner { flex-wrap: wrap; padding-block: 12px; gap: 8px; }
}
@media (max-width: 540px) {
  .topbar-inner, .workspace { width: calc(100% - 28px); }
  .workspace { padding-block: 18px 28px; }
  .card { padding: 17px; }
  .two-up, .step-list { grid-template-columns: 1fr; }
}
"""

NAVIGATION = """
const tabs = Array.from(document.querySelectorAll('[role="tab"]'));
const settings = document.getElementById('mcphub-instellingen');
function selectTab(name, focus = false) {
  for (const tab of tabs) {
    const active = tab.id === 'tab-' + name;
    tab.setAttribute('aria-selected', String(active));
    tab.tabIndex = active ? 0 : -1;
    document.getElementById(tab.getAttribute('aria-controls')).hidden = !active;
    if (active && focus) tab.focus();
  }
}
function selectHash() {
  if (location.hash === '#mcphub-instellingen' && settings) {
    selectTab('geavanceerd');
    settings.focus();
    settings.scrollIntoView({block: 'start'});
  } else if (location.hash === '#youtube-accounts') {
    selectTab('overzicht');
    const accounts = document.getElementById('youtube-accounts');
    accounts.focus();
    accounts.scrollIntoView({block: 'start'});
  } else {
    selectTab(location.hash === '#geavanceerd' ? 'geavanceerd' : 'overzicht');
  }
}
for (const [index, tab] of tabs.entries()) {
  tab.addEventListener('click', () => {
    const name = tab.id.slice(4);
    history.replaceState(null, '', '#' + name);
    selectTab(name, true);
  });
  tab.addEventListener('keydown', (event) => {
    const next = {ArrowLeft: (index + tabs.length - 1) % tabs.length,
      ArrowRight: (index + 1) % tabs.length, Home: 0, End: tabs.length - 1}[event.key];
    if (Number.isInteger(next)) {
      event.preventDefault();
      tabs[next].click();
    }
  });
}
document.querySelectorAll('a[href="#mcphub-instellingen"]').forEach((link) => {
  link.addEventListener('click', (event) => {
    if (!settings) return;
    event.preventDefault();
    history.replaceState(null, '', '#mcphub-instellingen');
    selectHash();
  });
});
window.addEventListener('hashchange', selectHash);
if (document.body.dataset.postResponse !== 'true' &&
    ['#mcphub-instellingen', '#geavanceerd', '#youtube-accounts'].includes(location.hash)) {
  selectHash();
} else {
  selectTab(document.body.dataset.initialTab);
}
"""


def page_start(nonce, *, initial_tab="overzicht", navigation="", post_response=False):
    post_marker = ' data-post-response="true"' if post_response else ""
    return ('<!doctype html><html lang="nl"><head><meta charset="utf-8">'
            f'<meta name="referrer" content="{REFERRER_POLICY}">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>YouTube MCP</title><style nonce="{nonce}">{STYLES}</style></head>'
            f'<body data-initial-tab="{initial_tab}"{post_marker}><header class="topbar"><div class="topbar-inner">'
            '<div class="brand"><svg aria-hidden="true" focusable="false" viewBox="0 0 32 32">'
            '<rect x="2" y="5" width="28" height="22" rx="7" fill="currentColor"/>'
            '<path d="M13 11l8 5-8 5z" fill="#FFFFFF"/></svg><h1>YouTube MCP</h1></div>'
            f'{navigation}</div></header>')


def policy(nonce, *, forms=True):
    form_source = "'self'" if forms else "'none'"
    return ("Content-Security-Policy", f"default-src 'none'; style-src 'nonce-{nonce}'; "
            f"script-src 'nonce-{nonce}'; connect-src 'self'; form-action {form_source}; "
            "base-uri 'none'; frame-ancestors 'self'")


def navigation(initial_tab, logout):
    tabs = []
    for name in ("overzicht", "geavanceerd"):
        selected = name == initial_tab
        tabs.append(f'<button type="button" role="tab" id="tab-{name}" aria-controls="panel-{name}" '
                    f'aria-selected="{str(selected).lower()}" tabindex="{0 if selected else -1}">{name.title()}</button>')
    return ('<div class="admin-nav"><div role="tablist" aria-label="Beheeronderdelen">'
            + "".join(tabs) + '</div><div class="logout">' + logout + '</div></div>')


def panel(name, initial_tab, content):
    hidden = " hidden" if name != initial_tab else ""
    return (f'<section id="panel-{name}" role="tabpanel" aria-labelledby="tab-{name}"{hidden}>'
            f'<h2 class="page-title">{name.title()}</h2>{content}</section>')
