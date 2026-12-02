'use strict';

const elemento = identificador => document.getElementById(identificador);
const ESTADOS_FINAIS = new Set(['done', 'error', 'cancelled', 'expired']);
const TAMANHO_PAGINA = 500;
let tokenCsrf = '';
let usuarioAtual = null;
let computadores = [];
let agenteAtual = null;
let compartilhamentoAtual = null;
let pastaAtual = '.';
let paginaAtual = 0;
let ocupado = false;
let temporizador = null;
let transferenciaAtual = null;

function avisar(mensagem, erro = false) {
  elemento('aviso').textContent = mensagem;
  elemento('aviso').classList.toggle('erro', erro);
  elemento('aviso').hidden = !mensagem;
}

function esperar(milissegundos) { return new Promise(resolver => setTimeout(resolver, milissegundos)); }

async function lerResposta(resposta) {
  const resultado = await resposta.json().catch(() => ({}));
  if (!resposta.ok) {
    if (resposta.status === 401 && usuarioAtual) {
      usuarioAtual = null;
      mostrarSessao();
    }
    const erro = new Error(resultado.message || `Não foi possível concluir a solicitação (${resposta.status}).`);
    erro.status = resposta.status;
    throw erro;
  }
  return resultado;
}

async function requisitar(caminho, metodo = 'GET', dados) {
  const resposta = await fetch(caminho, {
    method: metodo, credentials: 'same-origin', signal: AbortSignal.timeout(60000),
    headers: {'Content-Type': 'application/json', 'X-CSRF-Token': tokenCsrf},
    body: dados === undefined ? undefined : JSON.stringify(dados)
  });
  return lerResposta(resposta);
}

/* Cliente binário: envia UM bloco (Blob) como application/octet-stream, sem Base64. */
async function enviarBinario(caminho, corpo, controlador) {
  const limite = setTimeout(() => controlador.abort(), 120000);
  try {
    const resposta = await fetch(caminho, {
      method: 'PUT', credentials: 'same-origin', signal: controlador.signal, body: corpo,
      headers: {'Content-Type': 'application/octet-stream', 'X-CSRF-Token': tokenCsrf}
    });
    return await lerResposta(resposta);
  } finally { clearTimeout(limite); }
}

function proteger(funcao) {
  return async evento => {
    evento?.preventDefault();
    try { await funcao(evento); } catch (erro) { avisar(erro.message, true); }
  };
}

function botao(texto, acao, classe = 'secundario') {
  const novo = document.createElement('button');
  novo.type = 'button'; novo.textContent = texto; novo.className = classe;
  novo.addEventListener('click', proteger(acao));
  return novo;
}

function formatarData(valor) {
  if (valor === null || valor === undefined) return '—';
  return new Date(typeof valor === 'number' ? valor * 1000 : valor).toLocaleString('pt-BR');
}

function formatarTamanho(tamanho) {
  if (tamanho === null || tamanho === undefined) return '—';
  if (tamanho < 1024) return `${tamanho} B`;
  if (tamanho < 1024 ** 2) return `${(tamanho / 1024).toFixed(1)} KiB`;
  if (tamanho < 1024 ** 3) return `${(tamanho / 1024 ** 2).toFixed(1)} MiB`;
  return `${(tamanho / 1024 ** 3).toFixed(2)} GiB`;
}

function juntar(pasta, nome) { return pasta === '.' ? nome : `${pasta}/${nome}`; }
function pastaPai(caminho) { return caminho.split('/').slice(0, -1).join('/') || '.'; }
function podeEscrever() { return !!agenteAtual?.can_write && compartilhamentoAtual?.mode === 'read_write'; }

function mostrarSessao() {
  clearInterval(temporizador);
  elemento('entrada').hidden = !!usuarioAtual;
  elemento('painel').hidden = !usuarioAtual;
  elemento('conta').hidden = !usuarioAtual;
  elemento('administracao').hidden = usuarioAtual?.role !== 'admin';
  elemento('nome-usuario').textContent = usuarioAtual?.name || '';
  elemento('explorador').hidden = true;
  agenteAtual = null; compartilhamentoAtual = null;
  elemento('arquivos').replaceChildren();
  elemento('convite').textContent = '';
  if (usuarioAtual) temporizador = setInterval(() => carregarComputadores().catch(erro => avisar(erro.message, true)), 5000);
}

async function iniciar() {
  const sessao = await requisitar('/api/session');
  tokenCsrf = sessao.csrf; usuarioAtual = sessao.user;
  mostrarSessao();
  if (usuarioAtual) {
    await carregarComputadores();
    if (usuarioAtual.role === 'admin') await carregarUsuarios();
  }
}

function preencherOpcoes(seletor, itens, rotulo = item => item.name) {
  const anterior = seletor.value;
  seletor.replaceChildren();
  for (const item of itens) {
    const opcao = document.createElement('option');
    opcao.value = item.id; opcao.textContent = rotulo(item);
    seletor.append(opcao);
  }
  if (itens.some(item => String(item.id) === anterior)) seletor.value = anterior;
}

function rotuloCompartilhamento(share) {
  return `${share.label} · ${share.mode === 'read' ? 'somente leitura' : 'leitura e escrita'}`;
}

async function abrirComputador(agente) {
  if (ocupado) return;
  if (!agente.shares?.length) throw new Error('Este agente não informou compartilhamentos. Atualize e reinicie o agente.');
  agenteAtual = agente; compartilhamentoAtual = agente.shares[0]; pastaAtual = '.'; paginaAtual = 0;
  preencherOpcoes(elemento('compartilhamento'), agente.shares, rotuloCompartilhamento);
  elemento('compartilhamento').value = compartilhamentoAtual.id;
  elemento('explorador').hidden = false;
  elemento('titulo-arquivos').textContent = `Arquivos de ${agente.name}`;
  await listarPasta('.');
  await carregarComputadores();
}

async function carregarComputadores() {
  computadores = await requisitar('/api/agents');
  const painel = elemento('computadores');
  painel.replaceChildren();
  if (!computadores.length) {
    const vazio = document.createElement('p');
    vazio.className = 'vazio'; vazio.textContent = 'Nenhum computador conectado. Autorize um agente ou solicite acesso ao administrador.';
    painel.append(vazio);
  }
  if (agenteAtual) {
    agenteAtual = computadores.find(agente => agente.id === agenteAtual.id) || null;
    compartilhamentoAtual = agenteAtual?.shares.find(share => share.id === compartilhamentoAtual?.id) || null;
    if (!agenteAtual || !compartilhamentoAtual) elemento('explorador').hidden = true;
    atualizarControles();
  }
  for (const agente of computadores) {
    const cartao = document.createElement('article');
    cartao.className = `computador${agenteAtual?.id === agente.id ? ' selecionado' : ''}`;
    const estado = document.createElement('span');
    estado.className = `estado${agente.online ? ' online' : ''}`;
    estado.textContent = agente.online ? 'ONLINE' : 'OFFLINE';
    const nome = document.createElement('h3'); nome.textContent = agente.name;
    const contato = document.createElement('p'); contato.textContent = `Último contato: ${formatarData(agente.last_seen)}`;
    const pastas = document.createElement('p'); pastas.className = 'compartilhamentos';
    pastas.textContent = agente.shares.length ? agente.shares.map(share => `${share.mode === 'read' ? '🔒' : '✎'} ${share.label}`).join(' · ') : 'Nenhum compartilhamento informado';
    const abrir = botao('Abrir arquivos →', () => abrirComputador(agente), '');
    abrir.disabled = !agente.online || ocupado;
    abrir.dataset.online = String(agente.online);
    cartao.append(estado, nome, contato, pastas, abrir);
    if (usuarioAtual?.role === 'admin') {
      const revogar = botao('Revogar', async () => {
        if (confirm(`Revogar o acesso de ${agente.name}? Operações já em execução podem terminar.`)) {
          await requisitar(`/api/agents/${agente.id}/revoke`, 'POST', {});
          await carregarComputadores();
        }
      });
      revogar.disabled = ocupado;
      cartao.append(revogar);
    }
    painel.append(cartao);
  }
  preencherOpcoes(elemento('agentes-permissao'), computadores);
}

function atualizarControles() {
  const habilitado = !!agenteAtual?.online && !!compartilhamentoAtual && !ocupado;
  document.querySelectorAll('#explorador button:not(.controle-transferencia), #explorador input, #explorador select')
    .forEach(controle => { controle.disabled = !habilitado; });
  document.querySelectorAll('[data-escrita]').forEach(controle => { controle.hidden = !podeEscrever(); });
  elemento('voltar').disabled = !habilitado || pastaAtual === '.';
  const somenteLeitura = compartilhamentoAtual?.mode === 'read';
  elemento('permissao-atual').textContent = podeEscrever() ? 'LEITURA E EDIÇÃO'
    : somenteLeitura ? 'SOMENTE LEITURA · COMPARTILHAMENTO PROTEGIDO PELO DONO DO COMPUTADOR' : 'SOMENTE LEITURA';
  elemento('aviso-leitura').hidden = !somenteLeitura;
  document.body.classList.toggle('ocupado', ocupado);
  document.querySelectorAll('#computadores button').forEach(controle => {
    controle.disabled = ocupado || controle.dataset.online === 'false';
  });
}

async function executarComando(dados) {
  if (!agenteAtual || !compartilhamentoAtual || ocupado) throw new Error('Aguarde a operação atual e selecione um computador.');
  ocupado = true; atualizarControles();
  avisar('Carregando... Aguardando o agente.');
  try {
    const criado = await requisitar(`/api/agents/${agenteAtual.id}/commands`, 'POST', {...dados, share_id: compartilhamentoAtual.id});
    const limite = Date.now() + 330000;
    while (Date.now() < limite) {
      const comando = await requisitar(`/api/commands/${criado.command_id}`);
      if (comando.status === 'done') { avisar(''); return {...comando.result, command_id: criado.command_id}; }
      if (comando.status === 'error') throw new Error(comando.result?.message || 'O agente não concluiu a operação.');
      await esperar(800);
    }
    throw new Error('Tempo de espera excedido. Atualize a pasta antes de repetir a operação.');
  } finally { ocupado = false; atualizarControles(); }
}

function mostrarCaminho() {
  const caminho = elemento('caminho'); caminho.replaceChildren();
  caminho.append(botao(`⌂ ${compartilhamentoAtual?.label || 'Pasta compartilhada'}`, () => listarPasta('.'), 'link'));
  if (pastaAtual === '.') return;
  let acumulado = '';
  for (const parte of pastaAtual.split('/')) {
    acumulado = juntar(acumulado || '.', parte);
    const destino = acumulado;
    caminho.append(document.createTextNode('/'), botao(parte, () => listarPasta(destino), 'link'));
  }
}

async function listarPasta(caminho = pastaAtual, pagina = 0) {
  elemento('arquivos').replaceChildren();
  const resultado = await executarComando({command: 'list_dir', path: caminho, offset: pagina * TAMANHO_PAGINA, limit: TAMANHO_PAGINA});
  pastaAtual = resultado.path; paginaAtual = pagina;
  mostrarCaminho(); mostrarArquivos(resultado); atualizarControles();
}

async function alterar(comando, caminho, parametros = {}) {
  await executarComando({command: comando, path: caminho, ...parametros});
  await listarPasta(); avisar('Operação concluída.');
}

function mostrarPaginacao(resultado, pesquisa) {
  const paginacao = elemento('paginacao');
  paginacao.hidden = pesquisa || !(resultado.has_more || paginaAtual > 0);
  if (paginacao.hidden) return;
  const inicio = resultado.offset + 1, fim = resultado.offset + resultado.items.length;
  elemento('pagina-texto').textContent = `Itens ${inicio.toLocaleString('pt-BR')}–${fim.toLocaleString('pt-BR')} de ${resultado.total.toLocaleString('pt-BR')}`;
  elemento('pagina-anterior').dataset.pagina = String(paginaAtual - 1);
  elemento('pagina-proxima').dataset.pagina = String(paginaAtual + 1);
  elemento('pagina-anterior').dataset.fim = String(paginaAtual === 0);
  elemento('pagina-proxima').dataset.fim = String(!resultado.has_more);
}

function mostrarArquivos(resultado, pesquisa = false) {
  const tabela = elemento('arquivos'); tabela.replaceChildren();
  const partes = [`${pesquisa ? 'Resultados: ' : ''}${resultado.items.length} item(ns)`];
  if (!pesquisa && resultado.total !== undefined && resultado.total !== resultado.items.length) partes.push(`${resultado.total.toLocaleString('pt-BR')} no total`);
  if (resultado.skipped) partes.push(`${resultado.skipped} sem permissão, protegidos ou links omitidos`);
  if (resultado.truncated) partes.push(pesquisa ? 'Resultados parciais: limite de tempo/quantidade atingido; refine o termo ou a pasta' : 'Pasta muito grande: listagem limitada');
  elemento('resumo-arquivos').textContent = partes.join(' · ');
  mostrarPaginacao(resultado, pesquisa);
  if (!resultado.items.length) {
    const linha = tabela.insertRow(); const celula = linha.insertCell(); celula.colSpan = 4;
    celula.textContent = pesquisa ? 'Nenhum resultado encontrado.' : 'Esta pasta está vazia.';
  }
  for (const item of resultado.items) {
    const linha = tabela.insertRow(); const nome = linha.insertCell();
    if (item.type === 'folder') nome.append(botao(`📁 ${item.name}`, () => listarPasta(item.path), 'link nome-arquivo'));
    else {
      const texto = document.createElement('span');
      texto.textContent = item.type === 'blocked' ? `🔒 ${item.name}` : `📄 ${item.name}`;
      if (item.type === 'blocked') { texto.className = 'bloqueado'; texto.title = item.reason || 'Sem permissão'; }
      nome.append(texto);
    }
    if (pesquisa) { const local = document.createElement('span'); local.className = 'subcaminho'; local.textContent = item.path; nome.append(local); }
    linha.insertCell().textContent = formatarTamanho(item.size);
    linha.insertCell().textContent = formatarData(item.modified);
    const acoes = linha.insertCell();
    if (item.type === 'blocked') { acoes.textContent = item.reason || 'Acesso negado'; acoes.className = 'motivo'; continue; }
    if (item.type === 'file') acoes.append(botao('Baixar', () => baixarArquivo(item)));
    if (podeEscrever()) {
      for (const [rotulo, comando] of [['Renomear', 'rename'], ['Copiar', 'copy'], ['Mover', 'move']]) {
        const acao = botao(rotulo, async () => {
          const destino = prompt(comando === 'rename' ? 'Novo nome, sem caminho:' : 'Caminho de destino completo, relativo ao compartilhamento (inclua o novo nome):', item.name);
          if (destino === null || !destino.trim()) return;
          if (comando === 'rename' && /[\\/]/.test(destino)) throw new Error('Informe apenas o novo nome.');
          const caminhoDestino = comando === 'rename' ? juntar(pastaPai(item.path), destino.trim()) : destino.trim();
          await alterar(comando, item.path, {destination: caminhoDestino});
        });
        acao.dataset.escrita = ''; acoes.append(acao);
      }
      const excluir = botao('Excluir', async () => {
        if (confirm(`Excluir permanentemente “${item.path}”${item.type === 'folder' ? ' e todo o seu conteúdo' : ''}? Esta ação não vai para a lixeira.`)) {
          await alterar('delete', item.path, {confirmed: true});
        }
      }, 'perigo');
      excluir.dataset.escrita = ''; acoes.append(excluir);
    }
  }
  atualizarControles();
}

/* ----- transferências por blocos -------------------------------------------------- */
function mostrarTransferencia(titulo, feitos, total, detalhe = '', estado = 'andamento') {
  elemento('transferencia').hidden = false;
  elemento('transferencia').dataset.estado = estado;
  elemento('transferencia-titulo').textContent = titulo;
  const barra = elemento('transferencia-progresso');
  if (total === null || total === undefined) barra.removeAttribute('value');
  else { barra.max = Math.max(total, 1); barra.value = total === 0 ? 1 : feitos; }
  const percentual = total ? ` · ${Math.floor((feitos / total) * 100)}%` : '';
  elemento('transferencia-detalhe').textContent = `${total === null || total === undefined ? '' : `${formatarTamanho(feitos)} de ${formatarTamanho(total)}${percentual}`}${detalhe ? ` · ${detalhe}` : ''}`;
  const ativa = estado === 'andamento';
  elemento('transferencia-cancelar').hidden = !ativa;
  elemento('transferencia-retomar').hidden = estado !== 'interrompida';
  elemento('transferencia-fechar').hidden = ativa;
}

function iniciarTransferencia(dados) {
  ocupado = true; atualizarControles();
  transferenciaAtual = {...dados, cancelada: false, controlador: new AbortController()};
  return transferenciaAtual;
}

function encerrarTransferencia() { ocupado = false; atualizarControles(); }

async function enviarBlocoComRetentativa(transferencia, indice, pedaco) {
  for (let tentativa = 0; ; tentativa++) {
    if (transferencia.cancelada) throw new Error('Transferência cancelada.');
    transferencia.controlador = new AbortController();
    try {
      return await enviarBinario(`/api/transfers/${transferencia.id}/chunks/${indice}`, pedaco, transferencia.controlador);
    } catch (erro) {
      const repetivel = erro.status === undefined || erro.status === 429 || erro.status >= 500;
      if (transferencia.cancelada || !repetivel || tentativa >= 3) throw erro;
      mostrarTransferencia(`Enviando ${transferencia.nome}`, transferencia.feitos, transferencia.tamanho, `falha de rede, nova tentativa ${tentativa + 1}/3…`);
      await esperar(1000 * 2 ** tentativa);
    }
  }
}

async function acompanharTransferencia(transferencia, descrever) {
  while (true) {
    const estado = await requisitar(`/api/transfers/${transferencia.id}`);
    if (estado.status === 'done') return estado;
    if (ESTADOS_FINAIS.has(estado.status)) throw new Error(estado.error || 'A transferência não foi concluída.');
    descrever(estado);
    await esperar(700);
  }
}

async function enviarBlocos(transferencia) {
  const estado = await requisitar(`/api/transfers/${transferencia.id}`);
  if (estado.status !== 'receiving') throw new Error(estado.error || 'Esta transferência não pode mais receber blocos.');
  const recebidos = new Set(estado.received || []);
  const bloco = estado.chunk_size;
  transferencia.feitos = estado.bytes_done;
  for (let indice = 0; indice < estado.total_chunks; indice++) {
    if (recebidos.has(indice)) continue;
    const pedaco = transferencia.arquivo.slice(indice * bloco, Math.min((indice + 1) * bloco, transferencia.tamanho));
    const resposta = await enviarBlocoComRetentativa(transferencia, indice, pedaco);
    transferencia.feitos = resposta.bytes_done;
    mostrarTransferencia(`Enviando ${transferencia.nome}`, transferencia.feitos, transferencia.tamanho, `bloco ${indice + 1} de ${estado.total_chunks}`);
  }
  mostrarTransferencia(`Enviando ${transferencia.nome}`, transferencia.tamanho, transferencia.tamanho, 'conferindo SHA-256 no servidor…');
  await requisitar(`/api/transfers/${transferencia.id}/finalize`, 'POST', {});
  await acompanharTransferencia(transferencia, () => mostrarTransferencia(
    `Processando no agente: ${transferencia.nome}`, null, null, 'o agente está gravando e verificando o arquivo'));
  mostrarTransferencia(`Concluído: ${transferencia.nome}`, transferencia.tamanho, transferencia.tamanho, 'arquivo gravado e verificado', 'concluida');
}

async function executarEnvio(transferencia) {
  try {
    await enviarBlocos(transferencia);
    transferenciaAtual = null;
    encerrarTransferencia();
    await listarPasta(pastaAtual, paginaAtual);
    avisar(`Arquivo “${transferencia.nome}” enviado e verificado.`);
  } catch (erro) {
    encerrarTransferencia();
    const podeRetomar = !transferencia.cancelada && (erro.status === undefined || erro.status >= 500 || erro.status === 429 || /Faltam blocos/.test(erro.message));
    mostrarTransferencia(transferencia.cancelada ? `Cancelado: ${transferencia.nome}` : `Erro: ${transferencia.nome}`,
      transferencia.feitos || 0, transferencia.tamanho, transferencia.cancelada ? 'envio cancelado' : erro.message, podeRetomar ? 'interrompida' : 'erro');
    if (!podeRetomar) transferenciaAtual = null;
    throw erro;
  }
}

async function enviarArquivo(arquivo) {
  if (!agenteAtual || !compartilhamentoAtual || ocupado) throw new Error('Aguarde a operação atual.');
  const caminho = juntar(pastaAtual, arquivo.name);
  const transferencia = iniciarTransferencia({tipo: 'upload', arquivo, nome: arquivo.name, tamanho: arquivo.size, feitos: 0});
  mostrarTransferencia(`Preparando ${arquivo.name}`, 0, arquivo.size);
  try {
    const criada = await requisitar(`/api/agents/${agenteAtual.id}/transfers`, 'POST',
      {direction: 'upload', share_id: compartilhamentoAtual.id, path: caminho, size: arquivo.size});
    transferencia.id = criada.transfer_id;
  } catch (erro) {
    encerrarTransferencia(); transferenciaAtual = null;
    mostrarTransferencia(`Erro: ${arquivo.name}`, 0, arquivo.size, erro.message, 'erro');
    throw erro;
  }
  await executarEnvio(transferencia);
}

async function baixarArquivo(item) {
  if (!agenteAtual || !compartilhamentoAtual || ocupado) throw new Error('Aguarde a operação atual.');
  const transferencia = iniciarTransferencia({tipo: 'download', nome: item.name, tamanho: item.size, feitos: 0});
  mostrarTransferencia(`Preparando download de ${item.name}`, null, null, 'aguardando o agente');
  try {
    const criada = await requisitar(`/api/agents/${agenteAtual.id}/transfers`, 'POST',
      {direction: 'download', share_id: compartilhamentoAtual.id, path: item.path});
    transferencia.id = criada.transfer_id;
    const estado = await acompanharTransferencia(transferencia, atual => {
      if (atual.status === 'receiving') mostrarTransferencia(`Agente enviando ${item.name}`, atual.bytes_done, atual.size, 'preparando no servidor');
      else mostrarTransferencia(`Preparando download de ${item.name}`, null, null, atual.status === 'processing' ? 'o agente está lendo o arquivo' : 'aguardando o agente');
    });
    mostrarTransferencia(`Pronto: ${item.name}`, estado.size, estado.size, 'download iniciado no navegador', 'concluida');
    const link = document.createElement('a');
    link.href = `/api/transfers/${transferencia.id}/download`; link.download = item.name;
    document.body.append(link); link.click(); link.remove();
  } catch (erro) {
    mostrarTransferencia(transferencia.cancelada ? `Cancelado: ${item.name}` : `Erro: ${item.name}`, transferencia.feitos, transferencia.tamanho,
      transferencia.cancelada ? 'download cancelado' : erro.message, 'erro');
    throw erro;
  } finally { transferenciaAtual = null; encerrarTransferencia(); }
}

async function cancelarTransferencia() {
  const transferencia = transferenciaAtual;
  if (!transferencia) return;
  if (!confirm(`Cancelar a transferência de “${transferencia.nome}”? Os dados temporários serão descartados.`)) return;
  transferencia.cancelada = true;
  transferencia.controlador?.abort();
  if (transferencia.id) await requisitar(`/api/transfers/${transferencia.id}/cancel`, 'POST', {}).catch(() => {});
  if (!ocupado) { transferenciaAtual = null; mostrarTransferencia(`Cancelado: ${transferencia.nome}`, transferencia.feitos, transferencia.tamanho, 'envio cancelado', 'erro'); }
}

/* ----- administração -------------------------------------------------------------- */
async function carregarUsuarios() {
  preencherOpcoes(elemento('usuarios-permissao'), (await requisitar('/api/users')).filter(usuario => usuario.role !== 'admin'));
}

async function carregarAuditoria() {
  const eventos = await requisitar('/api/audit');
  elemento('auditoria').replaceChildren();
  for (const evento of eventos) {
    const linha = elemento('auditoria').insertRow();
    for (const valor of [formatarData(evento.created_at), evento.actor, evento.action, evento.detail || evento.agent_id || '—']) linha.insertCell().textContent = valor;
  }
}

elemento('formulario-login').addEventListener('submit', proteger(async evento => {
  const campos = evento.target.elements;
  const sessao = await requisitar('/api/session'); tokenCsrf = sessao.csrf;
  await requisitar('/api/login', 'POST', {name: campos.usuario.value});
  evento.target.reset(); avisar(''); await iniciar();
}));
elemento('sair').addEventListener('click', proteger(async () => {
  if (ocupado) throw new Error('Aguarde a operação atual antes de sair.');
  await requisitar('/api/logout', 'POST', {}); await iniciar();
}));
elemento('atualizar-computadores').addEventListener('click', proteger(carregarComputadores));
elemento('atualizar-arquivos').addEventListener('click', proteger(() => listarPasta(pastaAtual, paginaAtual)));
elemento('voltar').addEventListener('click', proteger(() => listarPasta(pastaPai(pastaAtual))));
elemento('compartilhamento').addEventListener('change', proteger(async evento => {
  const escolhido = agenteAtual?.shares.find(share => share.id === evento.target.value);
  if (!escolhido || ocupado) { evento.target.value = compartilhamentoAtual?.id || ''; return; }
  compartilhamentoAtual = escolhido; pastaAtual = '.';
  await listarPasta('.');
}));
for (const identificador of ['pagina-anterior', 'pagina-proxima']) {
  elemento(identificador).addEventListener('click', proteger(async evento => {
    if (evento.currentTarget.dataset.fim === 'true') return;
    await listarPasta(pastaAtual, Number(evento.currentTarget.dataset.pagina));
  }));
}
elemento('nova-pasta').addEventListener('click', proteger(async () => {
  const nome = prompt('Nome da nova pasta:');
  if (nome?.trim()) await alterar('mkdir', juntar(pastaAtual, nome.trim()));
}));
elemento('enviar-arquivo').addEventListener('click', () => elemento('arquivo-upload').click());
elemento('arquivo-upload').addEventListener('change', proteger(async evento => {
  const arquivo = evento.target.files[0]; evento.target.value = '';
  if (arquivo) await enviarArquivo(arquivo);
}));
elemento('transferencia-cancelar').addEventListener('click', proteger(cancelarTransferencia));
elemento('transferencia-retomar').addEventListener('click', proteger(async () => {
  const transferencia = transferenciaAtual;
  if (!transferencia || ocupado) return;
  ocupado = true; atualizarControles();
  transferencia.cancelada = false;
  mostrarTransferencia(`Retomando ${transferencia.nome}`, transferencia.feitos, transferencia.tamanho, 'enviando apenas os blocos que faltam');
  await executarEnvio(transferencia);
}));
elemento('transferencia-fechar').addEventListener('click', () => {
  if (transferenciaAtual && !ocupado) {
    requisitar(`/api/transfers/${transferenciaAtual.id}/cancel`, 'POST', {}).catch(() => {});
    transferenciaAtual = null;
  }
  elemento('transferencia').hidden = true;
});
elemento('formulario-pesquisa').addEventListener('submit', proteger(async evento => {
  const resultado = await executarComando({command: 'search', path: pastaAtual, query: evento.target.elements.consulta.value});
  mostrarArquivos(resultado, true);
}));
elemento('gerar-convite').addEventListener('click', proteger(async () => {
  const convite = await requisitar('/api/enrollments', 'POST', {});
  elemento('convite').textContent = `${convite.token}\nVálido por 10 minutos. Uso único.`;
}));
elemento('formulario-usuario').addEventListener('submit', proteger(async evento => {
  const campos = evento.target.elements;
  await requisitar('/api/users', 'POST', {name: campos.nome.value, role: campos.perfil.value});
  evento.target.reset(); await carregarUsuarios(); avisar('Usuário criado. Defina o acesso aos computadores.');
}));
elemento('formulario-permissao').addEventListener('submit', proteger(async evento => {
  const campos = evento.target.elements;
  await requisitar(`/api/agents/${campos.agente.value}/permissions`, 'PUT', {user_id: Number(campos.usuario.value), level: campos.nivel.value});
  avisar('Permissão atualizada.');
}));
elemento('atualizar-auditoria').addEventListener('click', proteger(carregarAuditoria));
elemento('detalhes-auditoria').addEventListener('toggle', proteger(async () => {
  if (elemento('detalhes-auditoria').open) await carregarAuditoria();
}));
window.addEventListener('beforeunload', evento => { if (transferenciaAtual && ocupado) evento.preventDefault(); });
iniciar().catch(erro => avisar(erro.message, true));
