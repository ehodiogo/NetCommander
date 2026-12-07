import { fetchJSON, lerDadosJSON, showToast } from './app.js';

const dados = lerDadosJSON('dados-mapa-sala') || [];
const grade = document.getElementById('mapa-sala');
if (grade) {
  const posicoes = new Map(dados.filter((m) => Number.isInteger(m.indice)).map((m) => [m.indice, m.id]));
  const editar = document.getElementById('editar-mapa');
  const salvar = document.getElementById('salvar-mapa');
  const cancelar = document.getElementById('cancelar-mapa');
  const pendentes = document.getElementById('mapa-pendentes');
  const aviso = document.getElementById('mapa-aviso');
  const conteudo = document.getElementById('mapa-conteudo');
  const alternar = document.getElementById('alternar-mapa');
  const chaveOculto = `nc-mapa-oculto-${grade.dataset.url}`;
  let snapshot = new Map(posicoes);
  let modoEdicao = false;
  let arrastado = null;

  function atualizarVisibilidade() {
    const oculto = window.localStorage.getItem(chaveOculto) === 'true';
    conteudo.classList.toggle('d-none', oculto);
    alternar.textContent = oculto ? 'Mostrar mapa' : 'Ocultar mapa';
    alternar.setAttribute('aria-expanded', String(!oculto));
  }

  function renderizar() {
    grade.replaceChildren();
    const ocupadas = [...posicoes.keys()];
    const linhas = modoEdicao ? 10 : ocupadas.length ? Math.max(...ocupadas.map((i) => Math.floor(i / 10))) + 1 : 0;
    const colunas = modoEdicao ? 10 : ocupadas.length ? Math.max(...ocupadas.map((i) => i % 10)) + 1 : 0;
    grade.style.setProperty('--nc-mapa-colunas', colunas || 10);
    grade.classList.toggle('d-none', !modoEdicao && ocupadas.length === 0);
    for (let linha = 0; linha < linhas; linha += 1) for (let coluna = 0; coluna < colunas; coluna += 1) {
      const i = linha * 10 + coluna;
      const celula = document.createElement('div');
      celula.className = 'nc-mapa-celula';
      celula.dataset.indice = i;
      celula.setAttribute('role', 'gridcell');
      const maquina = dados.find((m) => m.id === posicoes.get(i));
      if (maquina) {
        celula.textContent = maquina.nome;
        celula.classList.add('ocupada');
        celula.title = maquina.nome;
        celula.setAttribute('aria-label', `${maquina.nome}, linha ${Math.floor(i / 10) + 1}, coluna ${(i % 10) + 1}`);
        if (modoEdicao) {
          celula.draggable = true;
          celula.classList.add('arrastavel');
        }
      } else {
        celula.textContent = modoEdicao ? '＋' : '';
        celula.setAttribute('aria-label', `Linha ${Math.floor(i / 10) + 1}, coluna ${(i % 10) + 1}, vazia`);
      }
      celula.addEventListener('dragstart', () => { arrastado = maquina?.id ?? null; });
      celula.addEventListener('dragover', (event) => { if (modoEdicao) event.preventDefault(); });
      celula.addEventListener('drop', (event) => {
        event.preventDefault();
        if (modoEdicao && arrastado !== null) colocar(arrastado, i);
      });
      celula.addEventListener('click', () => {
        if (!modoEdicao) return;
        const atual = posicoes.get(i);
        if (atual !== undefined) { posicoes.delete(i); renderizar(); return; }
        if (arrastado !== null) colocar(arrastado, i);
      });
      grade.appendChild(celula);
    }
    const alocadas = new Set(posicoes.values());
    pendentes.replaceChildren();
    dados.filter((m) => !alocadas.has(m.id)).forEach((m) => {
      const chip = document.createElement('button');
      chip.type = 'button'; chip.className = 'nc-mapa-pendente'; chip.textContent = m.nome;
      chip.draggable = modoEdicao; chip.addEventListener('dragstart', () => { arrastado = m.id; });
      chip.addEventListener('click', () => { if (modoEdicao) arrastado = m.id; });
      pendentes.appendChild(chip);
    });
    document.getElementById('mapa-sem-posicao').classList.toggle('d-none', alocadas.size === dados.length);
    grade.classList.toggle('modo-edicao', modoEdicao);
    editar.classList.toggle('d-none', modoEdicao);
    salvar.classList.toggle('d-none', !modoEdicao);
    cancelar.classList.toggle('d-none', !modoEdicao);
    aviso.textContent = modoEdicao ? 'Arraste um computador até uma célula. Clique em uma máquina posicionada para removê-la da grade.' : 'Use Editar mapa para organizar os computadores.';
    if (!modoEdicao && ocupadas.length === 0) aviso.textContent = dados.length ? 'Nenhum computador posicionado.' : 'Esta sala ainda não tem computadores cadastrados.';
  }

  function colocar(id, indice) {
    for (const [celula, maquinaId] of posicoes) if (maquinaId === id || celula === indice) posicoes.delete(celula);
    posicoes.set(indice, id); arrastado = null; renderizar();
  }

  editar.addEventListener('click', () => { snapshot = new Map(posicoes); modoEdicao = true; renderizar(); });
  cancelar.addEventListener('click', () => { posicoes.clear(); snapshot.forEach((v, k) => posicoes.set(k, v)); modoEdicao = false; renderizar(); });
  salvar.addEventListener('click', async () => {
    const payload = Object.fromEntries([...posicoes].map(([indice, id]) => [String(id), indice]));
    const resposta = await fetchJSON(grade.dataset.url, { method: 'POST', body: JSON.stringify({ posicoes: payload }), headers: { 'Content-Type': 'application/json' } });
    if (!resposta.ok || !resposta.dados?.ok) { showToast(resposta.dados?.erros?.[0] || 'Não foi possível salvar o mapa.', 'error'); return; }
    modoEdicao = false; renderizar(); showToast('Mapa salvo.', 'success');
  });
  alternar.addEventListener('click', () => {
    window.localStorage.setItem(chaveOculto, String(window.localStorage.getItem(chaveOculto) !== 'true'));
    atualizarVisibilidade();
  });
  atualizarVisibilidade();
  renderizar();
}
