// Page d'autorisation du micro : le document « offscreen » ne peut pas
// afficher la question de Chrome ; une fois l'autorisation accordée ici (à
// l'origine de l'extension), il peut utiliser le micro.
const out = document.getElementById('result');
document.getElementById('ask').addEventListener('click', async () => {
  try {
    const s = await navigator.mediaDevices.getUserMedia({ audio: true });
    s.getTracks().forEach((t) => t.stop()); // aucun enregistrement ici
    out.className = 'okmsg';
    out.textContent = 'Micro autorisé. Vous pouvez fermer cette page et cliquer sur « Démarrer » dans le panneau.';
  } catch (e) {
    out.className = 'komsg';
    out.textContent = e && e.name === 'NotAllowedError'
      ? 'Autorisation refusée. Pour la changer : icône de cadenas / réglages du site de cette page → Micro → Autoriser. '
        + 'Vous pouvez aussi transcrire sans votre micro (case « Mon micro » décochée).'
      : `Micro indisponible : ${e && e.message || e}`;
  }
});
