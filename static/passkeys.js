// Passkeys (WebAuthn) : ajout dans Réglages, connexion sur la page de login. Fichier externe (CSP).
(() => {
  if (!window.PublicKeyCredential) return;  // navigateur trop ancien : on garde mot de passe + code
  const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
  const enc = buf => btoa(String.fromCharCode(...new Uint8Array(buf)))
    .replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  const dec = s => Uint8Array.from(atob(s.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - s.length % 4) % 4)),
    c => c.charCodeAt(0)).buffer;
  const post = async (url, body) => {
    const r = await fetch(url, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
      body: typeof body === 'string' ? body : JSON.stringify(body || {}),
    });
    let data = {};
    try { data = await r.json(); } catch (_) { data = { error: r.status === 429 ? 'Trop de tentatives, réessaie plus tard.' : 'Erreur serveur.' }; }
    if (!r.ok || data.ok === false) throw new Error(data.error || 'Erreur.');
    return data;
  };
  const show = (el, msg) => { if (el) { el.textContent = msg; el.hidden = !msg; } };
  const cancelled = e => e && (e.name === 'NotAllowedError' || e.name === 'AbortError');

  // ---- Connexion
  const loginBtn = document.getElementById('pk-login');
  if (loginBtn) {
    loginBtn.hidden = false;
    document.getElementById('pk-or')?.removeAttribute('hidden');
    const msg = document.getElementById('pk-msg');
    loginBtn.addEventListener('click', async () => {
      show(msg, '');
      loginBtn.disabled = true;
      try {
        const o = await post('/login/passkey/options');
        o.challenge = dec(o.challenge);
        (o.allowCredentials || []).forEach(c => { c.id = dec(c.id); });
        const c = await navigator.credentials.get({ publicKey: o });
        const r = c.response;
        const next = new URLSearchParams(location.search).get('next') || '';
        const res = await post('/login/passkey/verify?next=' + encodeURIComponent(next), JSON.stringify({
          id: c.id, rawId: enc(c.rawId), type: c.type,
          response: {
            clientDataJSON: enc(r.clientDataJSON), authenticatorData: enc(r.authenticatorData),
            signature: enc(r.signature), userHandle: r.userHandle ? enc(r.userHandle) : null,
          },
          clientExtensionResults: c.getClientExtensionResults(), authenticatorAttachment: c.authenticatorAttachment,
        }));
        location.href = res.next;
      } catch (e) {
        show(msg, cancelled(e) ? '' : e.message);
        loginBtn.disabled = false;
      }
    });
  }

  // ---- Ajout (Réglages)
  const addForm = document.getElementById('pk-add');
  if (addForm) {
    addForm.hidden = false;
    document.getElementById('pk-unsupported')?.setAttribute('hidden', '');
    const msg = document.getElementById('pk-add-msg');
    addForm.addEventListener('submit', async ev => {
      ev.preventDefault();
      show(msg, '');
      const btn = addForm.querySelector('button');
      btn.disabled = true;
      try {
        const o = await post('/passkeys/register/options', {
          name: addForm.elements.name.value, code: addForm.elements.code.value,
        });
        o.challenge = dec(o.challenge);
        o.user.id = dec(o.user.id);
        (o.excludeCredentials || []).forEach(c => { c.id = dec(c.id); });
        const c = await navigator.credentials.create({ publicKey: o });
        const r = c.response;
        await post('/passkeys/register/verify', JSON.stringify({
          id: c.id, rawId: enc(c.rawId), type: c.type,
          response: {
            clientDataJSON: enc(r.clientDataJSON), attestationObject: enc(r.attestationObject),
            transports: r.getTransports ? r.getTransports() : [],
          },
          clientExtensionResults: c.getClientExtensionResults(), authenticatorAttachment: c.authenticatorAttachment,
        }));
        location.reload();
      } catch (e) {
        show(msg, cancelled(e) ? 'Annulé.' : (e.name === 'InvalidStateError' ? 'Cette passkey est déjà enregistrée.' : e.message));
        btn.disabled = false;
      }
    });
  }
})();
