/* historico.js - chevron de colapso do histórico de disparos */

import { fetchJSON, showToast } from './app.js';

document.querySelectorAll('[data-alternar-mapa-historico]').forEach((botao) => {
  const id = botao.dataset.alternarMapaHistorico;
  const mapa = document.getElementById(`mapa-historico-${id}`);
  const chave = `nc-mapa-historico-oculto-${id}`;
  if (!mapa) return;
  const atualizar = () => {
    const oculto = window.localStorage.getItem(chave) === 'true';
    mapa.classList.toggle('d-none', oculto);
    botao.textContent = oculto ? 'Mostrar mapa' : 'Ocultar mapa';
    botao.setAttribute('aria-expanded', String(!oculto));
  };
  botao.addEventListener('click', () => {
    window.localStorage.setItem(chave, String(window.localStorage.getItem(chave) !== 'true'));
    atualizar();
  });
  atualizar();
});

const iconeHistorico = document.getElementById('iconeHistorico');
const historicoCollapse = document.getElementById('historicoCollapse');

if (iconeHistorico && historicoCollapse) {
  historicoCollapse.addEventListener('show.bs.collapse', () =>
    iconeHistorico.classList.add('rotated'),
  );
  historicoCollapse.addEventListener('hide.bs.collapse', () =>
    iconeHistorico.classList.remove('rotated'),
  );
}

/* Gavetas de output por resultado (uma por máquina em cada disparo) */
document.querySelectorAll('[data-bs-target^="#outputResultado"]').forEach((toggle) => {
  const icone = toggle.querySelector('.chevron-collapse');
  const alvo = document.querySelector(toggle.getAttribute('data-bs-target'));
  if (!icone || !alvo) return;

  alvo.addEventListener('show.bs.collapse', () => icone.classList.add('rotated'));
  alvo.addEventListener('hide.bs.collapse', () => icone.classList.remove('rotated'));
});

/* Limpeza do histórico de execuções finalizadas */
const btnLimparHistorico = document.getElementById('btnLimparHistorico');
const modalLimparHistorico = document.getElementById('modalLimparHistorico');
const btnConfirmaLimpar = document.getElementById('btnConfirmaLimparHistorico');

if (btnLimparHistorico && modalLimparHistorico && btnConfirmaLimpar) {
  const modal = new bootstrap.Modal(modalLimparHistorico);

  btnLimparHistorico.addEventListener('click', () => {
    modal.show();
  });

  btnConfirmaLimpar.addEventListener('click', async () => {
    const { ok, dados } = await fetchJSON('/api/execucoes/limpar/', { method: 'POST' });
    if (ok && dados?.ok) {
      modal.hide();
      showToast(`${dados.dados.removidas} execução(ões) apagada(s) do histórico.`, 'success');
      setTimeout(() => window.location.reload(), 400);
    } else {
      showToast(dados?.erros?.[0] || 'Erro ao apagar o histórico.', 'error');
    }
  });
}
