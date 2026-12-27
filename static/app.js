// JS externe (la CSP interdit les scripts et gestionnaires inline)
document.addEventListener('click', e => {
  const el = e.target;
  if (el.closest('[data-toggle-nav]')) { document.body.classList.toggle('nav-open'); return; }
  if (document.body.classList.contains('nav-open') && !el.closest('.side')) document.body.classList.remove('nav-open');
  const conf = el.closest('[data-confirm]');
  if (conf && !confirm(conf.dataset.confirm)) { e.preventDefault(); return; }
  const sh = el.closest('a[data-share]');
  if (sh) { e.preventDefault(); sharePdf(sh); return; }
  if (el.closest('[data-print]')) { print(); return; }
  if (el.closest('[data-add-row]')) { addRow(); return; }
  const tab = el.closest('[data-tab]');
  if (tab) { // onglets (Réglages : textes par langue)
    tab.parentElement.querySelectorAll('[data-tab]').forEach(t => {
      t.setAttribute('aria-selected', t === tab);
      document.getElementById(t.dataset.tab).hidden = t !== tab;
    });
    return;
  }
  const del = el.closest('[data-del-row]');
  if (del) { delRow(del); return; }
  const row = el.closest('tr[data-href]');
  if (row && !el.closest('a,button,input,select')) location.href = row.dataset.href;
});
document.addEventListener('change', e => {
  if (e.target.matches('select[data-autosubmit]')) e.target.form.submit();
  if (e.target.matches('select[data-intro-lang]')) { // langue du document : intro par défaut de cette langue
    const intro = document.getElementById('intro'), opts = [...e.target.options];
    // seulement si l'intro est vide ou encore celle d'une langue (jamais un texte modifié à la main)
    if (!intro.value.trim() || opts.some(o => o.dataset.intro === intro.value))
      intro.value = e.target.selectedOptions[0].dataset.intro;
  }
});

// Partage d'un PDF sur téléphone : ouvre la feuille de partage du système (WhatsApp, Mail, Fichiers…)
const canShare = () => { // seulement sur écran tactile ; ailleurs, le bouton « Télécharger » suffit
  try {
    return matchMedia('(pointer: coarse)').matches
      && navigator.canShare({ files: [new File(['x'], 'x.pdf', { type: 'application/pdf' })] });
  } catch (_) { return false; }
};
if (canShare()) document.querySelectorAll('a[data-share]').forEach(a => { a.hidden = false; });
async function sharePdf(a) {
  if (a.busy) return;
  a.busy = true;
  a.label = a.label || a.textContent;
  try {
    if (!a.file) {
      a.textContent = '⏳ …';
      const r = await fetch(a.href), type = r.headers.get('Content-Type') || '';
      if (!r.ok || !type.startsWith('application/pdf')) throw new Error('pdf'); // ex. session expirée
      const name = /filename="?([^";]+)/.exec(r.headers.get('Content-Disposition') || '');
      a.file = new File([await r.blob()], name ? name[1] : 'document.pdf', { type: 'application/pdf' });
    }
    a.textContent = a.label;
    await navigator.share({ files: [a.file] });
    a.file = null; // prochain partage : version à jour
  } catch (err) {
    a.textContent = a.label;
    if (err.name === 'AbortError') a.file = null; // partage fermé par l'utilisateur
    else if (err.name === 'NotAllowedError' && a.file && !a.retried) { // réseau lent : le navigateur veut un nouvel appui
      a.retried = true;
      a.textContent = '✔ PDF prêt : appuie encore';
    } else location.href = a.href; // téléchargement classique (ou page de connexion)
  } finally { a.busy = false; }
}

// Éditeur de positions (formulaire facture / devis)
const tbl = document.getElementById('lines');
function rows() { return [...tbl.querySelectorAll('tr')].filter(r => r.querySelector('[name=l_desc]')); }
function recalc() {
  let t = 0;
  rows().forEach(r => {
    const v = (+r.querySelector('[name=l_qty]').value || 0) * (+r.querySelector('[name=l_price]').value || 0);
    // prix oublié = total 0 = facture sans QR code : obligatoire dès que la ligne a une description
    r.querySelector('[name=l_price]').required = !!r.querySelector('[name=l_desc]').value.trim();
    r.querySelector('.lt').textContent = v.toFixed(2); t += v;
  });
  document.getElementById('total').textContent = t.toFixed(2);
}
function addRow() {
  const rs = rows(), n = rs[rs.length - 1].cloneNode(true);
  n.querySelectorAll('input').forEach(i => i.value = i.name === 'l_qty' ? 1 : '');
  rs[rs.length - 1].after(n); recalc();
}
function delRow(b) { if (rows().length > 1) b.closest('tr').remove(); recalc(); }
if (tbl) { tbl.addEventListener('input', recalc); recalc(); }
