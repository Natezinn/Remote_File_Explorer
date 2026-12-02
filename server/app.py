import hashlib
import json
import os
import secrets
import sqlite3
import sys
import time
import uuid
from datetime import timedelta
from functools import wraps
from pathlib import Path

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from flask import Flask, Response, abort, g, jsonify, render_template, request, send_file, session
from werkzeug.exceptions import HTTPException

from comum.protocolo import (COMANDOS_ESCRITA, GIB, MIB, MODOS, PADRAO_COMPARTILHAMENTO, PADRAO_UUID,
                             formatar_bytes, inteiro_do_ambiente, limite_transferencia_configurado,
                             normalizar_caminho, tamanho_chunk_configurado, tamanho_do_chunk, total_chunks,
                             validar_comando, validar_compartilhamento, validar_sha256)
from server.database import (ESTADOS_ATIVOS, auditar, conectar, encerrar_transferencia, expirar,
                             inicializar)
from server.transferencias import Armazenamento, garantir_fora

LIMITE_RESULTADO = 4 * MIB
SEM_SENHA = 'sem-senha'  # coluna mantida por compatibilidade; o login usa só o nome


class EspacoInsuficiente(HTTPException):
    code = 507
    description = 'Espaço insuficiente no servidor.'


def resumo_token(token):
    return hashlib.sha256(token.encode()).hexdigest()


def criar_aplicacao(configuracao=None):
    aplicacao = Flask(__name__)
    pasta_dados = Path(os.getenv('REMOTE_EXPLORER_DATA', Path(__file__).parent / 'data'))
    aplicacao.config.update(
        DATABASE=str(pasta_dados / 'explorer.db'), SECRET_KEY=None,
        # Limite por requisição (JSON ou UM bloco). Arquivos grandes passam em vários blocos.
        MAX_CONTENT_LENGTH=12 * MIB,
        TRANSFER_DIR=os.getenv('REMOTE_EXPLORER_TRANSFER_DIR', str(pasta_dados / 'transfers')),
        TRANSFER_CHUNK_SIZE=tamanho_chunk_configurado(),
        MAX_TRANSFER_SIZE=limite_transferencia_configurado(),
        TRANSFER_QUOTA=inteiro_do_ambiente('REMOTE_EXPLORER_TRANSFER_QUOTA', 4 * GIB, MIB, 1024 * GIB),
        TRANSFER_MIN_FREE=inteiro_do_ambiente('REMOTE_EXPLORER_TRANSFER_MIN_FREE', 256 * MIB, 0, 1024 * GIB),
        TRANSFER_MAX_ACTIVE_USER=inteiro_do_ambiente('REMOTE_EXPLORER_TRANSFERS_PER_USER', 3, 1, 100),
        TRANSFER_MAX_ACTIVE_AGENT=inteiro_do_ambiente('REMOTE_EXPLORER_TRANSFERS_PER_AGENT', 6, 1, 100),
        TRANSFER_IDLE_TIMEOUT=inteiro_do_ambiente('REMOTE_EXPLORER_TRANSFER_IDLE', 900, 30, 86400),
        COMMAND_IDLE_TIMEOUT=inteiro_do_ambiente('REMOTE_EXPLORER_COMMAND_IDLE', 300, 30, 86400),
        TRANSFER_MAX_DURATION=inteiro_do_ambiente('REMOTE_EXPLORER_TRANSFER_MAX_DURATION', 6 * 3600, 60, 7 * 86400),
        TRANSFER_RETENTION=inteiro_do_ambiente('REMOTE_EXPLORER_TRANSFER_RETENTION', 3600, 60, 86400),
        SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Strict',
        SESSION_COOKIE_SECURE=bool(os.getenv('REMOTE_EXPLORER_TLS_CERT')),
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
    )
    aplicacao.config.update(configuracao or {})
    if not aplicacao.config['SECRET_KEY']:
        pasta_dados.mkdir(parents=True, exist_ok=True)
        arquivo_chave = pasta_dados / 'session.key'
        try:
            with arquivo_chave.open('x', encoding='utf-8') as arquivo:
                arquivo.write(secrets.token_hex(32))
            arquivo_chave.chmod(0o600)
        except FileExistsError:
            pass
        aplicacao.config['SECRET_KEY'] = arquivo_chave.read_text(encoding='utf-8')
    inicializar(aplicacao.config['DATABASE'])
    if aplicacao.config['TRANSFER_CHUNK_SIZE'] + MIB > aplicacao.config['MAX_CONTENT_LENGTH']:
        raise ValueError('MAX_CONTENT_LENGTH deve ser maior que o tamanho do bloco.')
    armazenamento = Armazenamento(garantir_fora(aplicacao.config['TRANSFER_DIR'], aplicacao.static_folder))
    aplicacao.extensions['transferencias'] = armazenamento

    def banco():
        return conectar(aplicacao.config['DATABASE'])

    def limites():
        configuracao = aplicacao.config
        return {'idle': configuracao['COMMAND_IDLE_TIMEOUT'], 'max_duration': configuracao['TRANSFER_MAX_DURATION'],
                'transfer_idle': configuracao['TRANSFER_IDLE_TIMEOUT'], 'retention': configuracao['TRANSFER_RETENTION']}

    def expirar_tudo(conexao):
        for nome in expirar(conexao, limites()):
            armazenamento.remover(nome)

    with banco() as conexao:
        expirar_tudo(conexao)
        validos = {linha['storage'] for linha in conexao.execute(
            "SELECT storage FROM transfers WHERE status IN ('created','receiving','ready','processing','done')")}
    armazenamento.limpar_orfaos(validos)

    def corpo():
        dados = request.get_json(silent=True)
        if not isinstance(dados, dict):
            abort(400, 'Envie um objeto JSON.')
        return dados

    def exigir_usuario(funcao):
        @wraps(funcao)
        def verificar(*argumentos, **nomeados):
            with banco() as conexao:
                usuario = conexao.execute('SELECT * FROM users WHERE id = ?', (session.get('usuario'),)).fetchone()
            if usuario is None:
                abort(401, 'Entre com seu nome de usuário.')
            g.usuario = dict(usuario)
            return funcao(*argumentos, **nomeados)
        return verificar

    def exigir_admin(funcao):
        @exigir_usuario
        @wraps(funcao)
        def verificar(*argumentos, **nomeados):
            if g.usuario['role'] != 'admin':
                abort(403, 'Operação exclusiva do administrador.')
            return funcao(*argumentos, **nomeados)
        return verificar

    def autenticar_agente(conexao, identificador):
        cabecalho = request.headers.get('Authorization', '')
        token = cabecalho.removeprefix('Bearer ') if cabecalho.startswith('Bearer ') else ''
        agente = conexao.execute('SELECT * FROM agents WHERE id = ? AND active = 1', (identificador,)).fetchone()
        if not agente or not token or not secrets.compare_digest(agente['token_hash'], resumo_token(token)):
            abort(401, 'Agente não autorizado.')
        return agente

    def permitir(conexao, identificador, escrita=False):
        agente = conexao.execute('SELECT * FROM agents WHERE id = ? AND active = 1', (identificador,)).fetchone()
        if not agente:
            abort(404, 'Computador não encontrado ou revogado.')
        if g.usuario['role'] != 'admin':
            permissao = conexao.execute('SELECT * FROM permissions WHERE user_id = ? AND agent_id = ?',
                                        (g.usuario['id'], identificador)).fetchone()
            if not permissao or (escrita and not permissao['can_write']):
                abort(403, 'Você não tem permissão para esta operação.')
        return agente

    def compartilhamentos_do_agente(agente):
        try:
            itens = json.loads(agente['shares'] or '[]')
        except (TypeError, ValueError):
            itens = []
        return itens if isinstance(itens, list) else []

    def exigir_compartilhamento(agente, share_id, escrita):
        share = next((item for item in compartilhamentos_do_agente(agente) if item.get('id') == share_id), None)
        if share is None:
            abort(404, 'Compartilhamento não encontrado ou não autorizado neste computador.')
        if escrita and share.get('mode') != 'read_write':
            abort(403, 'Este compartilhamento é somente leitura. Nenhuma alteração foi feita.')
        return share

    def validar_compartilhamentos_recebidos(itens):
        if not isinstance(itens, list) or len(itens) > 20:
            abort(400, 'Lista de compartilhamentos inválida.')
        resultado, vistos = [], set()
        for item in itens:
            if (not isinstance(item, dict) or not isinstance(item.get('id'), str)
                    or not PADRAO_COMPARTILHAMENTO.fullmatch(item['id']) or item['id'] in vistos
                    or not isinstance(item.get('label'), str) or not 1 <= len(item['label']) <= 80
                    or item.get('mode') not in MODOS):
                abort(400, 'Lista de compartilhamentos inválida.')
            vistos.add(item['id'])
            resultado.append({'id': item['id'], 'label': item['label'], 'mode': item['mode']})
        return json.dumps(resultado)

    @aplicacao.before_request
    def proteger_requisicao():
        caminho = request.path
        rota_agente = (caminho == '/api/agents/register'
                       or caminho.startswith('/api/agent/')
                       or caminho.endswith('/heartbeat')
                       or caminho.endswith('/commands/next')
                       or caminho.endswith('/result'))
        if request.method in {'POST', 'PUT', 'DELETE', 'PATCH'} and not rota_agente:
            recebido = request.headers.get('X-CSRF-Token', '')
            esperado = session.get('csrf', '')
            if not esperado or not secrets.compare_digest(recebido, esperado):
                abort(403, 'Sessão expirada. Atualize a página e tente novamente.')

    @aplicacao.after_request
    def proteger_resposta(resposta):
        resposta.headers['X-Content-Type-Options'] = 'nosniff'
        resposta.headers['X-Frame-Options'] = 'DENY'
        resposta.headers['Referrer-Policy'] = 'same-origin'
        resposta.headers['Content-Security-Policy'] = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        resposta.headers['Cache-Control'] = 'no-store'
        if aplicacao.config['SESSION_COOKIE_SECURE']:
            resposta.headers['Strict-Transport-Security'] = 'max-age=86400'
        return resposta

    @aplicacao.errorhandler(HTTPException)
    def erro_http(erro):
        return jsonify(message=erro.description), erro.code

    @aplicacao.errorhandler(ValueError)
    def erro_validacao(erro):
        return jsonify(message=str(erro)), 400

    @aplicacao.errorhandler(sqlite3.OperationalError)
    def erro_banco(erro):
        aplicacao.logger.error('Falha no SQLite: %s', erro)
        return jsonify(message='Banco temporariamente indisponível. Tente novamente.'), 503

    @aplicacao.get('/')
    def inicio():
        return render_template('index.html')

    @aplicacao.get('/api/session')
    def obter_sessao():
        if 'csrf' not in session:
            session['csrf'] = secrets.token_urlsafe(32)
        with banco() as conexao:
            usuario = conexao.execute('SELECT id, name, role FROM users WHERE id = ?', (session.get('usuario'),)).fetchone()
        return jsonify(user=dict(usuario) if usuario else None, csrf=session['csrf'])

    @aplicacao.post('/api/login')
    def entrar():
        dados = corpo()
        # Login apenas pelo nome de usuário (sem senha), por escolha do projeto.
        nome = dados.get('name')
        if not isinstance(nome, str) or not 1 <= len(nome.strip()) <= 50:
            abort(400, 'Informe o nome de usuário.')
        nome = nome.strip()
        endereco = request.remote_addr or 'desconhecido'
        with banco() as conexao:
            conexao.execute('BEGIN IMMEDIATE')
            conexao.execute('DELETE FROM login_attempts WHERE created_at < ?', (time.time() - 60,))
            tentativas = conexao.execute('SELECT count(*) FROM login_attempts WHERE address = ?', (endereco,)).fetchone()[0]
            if tentativas >= 5:
                abort(429, 'Aguarde um minuto antes de tentar novamente.')
            conexao.execute('INSERT INTO login_attempts VALUES(?,?)', (endereco, time.time()))
            usuario = conexao.execute('SELECT * FROM users WHERE name = ?', (nome,)).fetchone()
        if not usuario:
            with banco() as conexao:
                auditar(conexao, endereco, 'login_recusado')
            abort(401, 'Usuário não encontrado.')
        session.clear()
        session.update(usuario=usuario['id'], csrf=secrets.token_urlsafe(32))
        session.permanent = True
        with banco() as conexao:
            auditar(conexao, nome, 'login')
        return jsonify(csrf=session['csrf'])

    @aplicacao.post('/api/logout')
    @exigir_usuario
    def sair():
        session.clear()
        return jsonify(ok=True)

    @aplicacao.get('/api/users')
    @exigir_admin
    def listar_usuarios():
        with banco() as conexao:
            return jsonify([dict(usuario) for usuario in conexao.execute('SELECT id, name, role FROM users ORDER BY name')])

    @aplicacao.post('/api/users')
    @exigir_admin
    def criar_usuario():
        dados = corpo()
        nome = validar_nome(dados.get('name'))
        perfil = dados.get('role', 'user')
        if not isinstance(perfil, str) or perfil not in {'user', 'admin'}:
            abort(400, 'Perfil inválido.')
        with banco() as conexao:
            try:
                conexao.execute('INSERT INTO users(name, password_hash, role, created_at) VALUES(?,?,?,?)',
                                (nome, SEM_SENHA, perfil, time.time()))
            except sqlite3.IntegrityError:
                abort(409, 'Este usuário já existe.')
            auditar(conexao, g.usuario['name'], 'criar_usuario', detalhe=f'{nome}: {perfil}')
        return jsonify(ok=True), 201

    @aplicacao.put('/api/agents/<identificador>/permissions')
    @exigir_admin
    def definir_permissao(identificador):
        dados = corpo()
        nivel = dados.get('level')
        if not isinstance(nivel, str) or nivel not in {'none', 'read', 'write'} or type(dados.get('user_id')) is not int:
            abort(400, 'Permissão inválida.')
        with banco() as conexao:
            permitir(conexao, identificador)
            if not conexao.execute('SELECT id FROM users WHERE id = ?', (dados['user_id'],)).fetchone():
                abort(404, 'Usuário não encontrado.')
            conexao.execute('DELETE FROM permissions WHERE user_id = ? AND agent_id = ?', (dados['user_id'], identificador))
            if nivel != 'none':
                conexao.execute('INSERT INTO permissions VALUES(?,?,?)', (dados['user_id'], identificador, int(nivel == 'write')))
            auditar(conexao, g.usuario['name'], 'permissao', identificador, detalhe=f"Usuário {dados['user_id']}: {nivel}")
        return jsonify(ok=True)

    @aplicacao.post('/api/enrollments')
    @exigir_admin
    def criar_convite():
        token = secrets.token_urlsafe(32)
        with banco() as conexao:
            expirar_tudo(conexao)
            conexao.execute('INSERT INTO enrollments VALUES(?,?,?)', (resumo_token(token), time.time(), time.time() + 600))
            auditar(conexao, g.usuario['name'], 'criar_convite')
        return jsonify(token=token, expires_in=600), 201

    @aplicacao.post('/api/agents/register')
    def registrar_agente():
        dados = corpo()
        nome = dados.get('name')
        if not isinstance(nome, str) or not 1 <= len(nome.strip()) <= 100:
            abort(400, 'Nome de computador inválido.')
        with banco() as conexao:
            conexao.execute('BEGIN IMMEDIATE')
            identificador = dados.get('agent_id')
            if identificador is not None and not isinstance(identificador, str):
                abort(400, 'Identificador inválido.')
            compartilhamentos = validar_compartilhamentos_recebidos(dados['shares']) if 'shares' in dados else None
            if identificador:
                autenticar_agente(conexao, identificador)
                conexao.execute('UPDATE agents SET name = ?, last_seen = ? WHERE id = ?', (nome, time.time(), identificador))
                if compartilhamentos is not None:
                    conexao.execute('UPDATE agents SET shares = ? WHERE id = ?', (compartilhamentos, identificador))
                return jsonify(agent_id=identificador)
            convite = dados.get('enrollment_token', '')
            if not isinstance(convite, str):
                abort(400, 'Código de cadastro inválido.')
            removidos = conexao.execute('DELETE FROM enrollments WHERE token_hash = ? AND expires_at > ?',
                                       (resumo_token(convite), time.time())).rowcount
            if not removidos:
                abort(401, 'Código de cadastro inválido, expirado ou já utilizado.')
            identificador, token = str(uuid.uuid4()), secrets.token_urlsafe(32)
            conexao.execute('INSERT INTO agents(id, name, token_hash, last_seen, created_at, shares) VALUES(?,?,?,?,?,?)',
                            (identificador, nome, resumo_token(token), time.time(), time.time(), compartilhamentos or '[]'))
            auditar(conexao, nome, 'registrar_agente', identificador)
            return jsonify(agent_id=identificador, token=token), 201

    @aplicacao.post('/api/agents/<identificador>/heartbeat')
    def heartbeat(identificador):
        dados = request.get_json(silent=True)
        compartilhamentos = None
        if isinstance(dados, dict) and 'shares' in dados:
            compartilhamentos = validar_compartilhamentos_recebidos(dados['shares'])
        with banco() as conexao:
            autenticar_agente(conexao, identificador)
            conexao.execute('UPDATE agents SET last_seen = ? WHERE id = ?', (time.time(), identificador))
            if compartilhamentos is not None:
                conexao.execute('UPDATE agents SET shares = ? WHERE id = ?', (compartilhamentos, identificador))
        return jsonify(ok=True)

    @aplicacao.get('/api/agents')
    @exigir_usuario
    def listar_agentes():
        with banco() as conexao:
            expirar_tudo(conexao)
            if g.usuario['role'] == 'admin':
                agentes = conexao.execute('SELECT id, name, last_seen, shares, 1 AS can_write FROM agents WHERE active = 1 ORDER BY name').fetchall()
            else:
                agentes = conexao.execute('''SELECT a.id, a.name, a.last_seen, a.shares, p.can_write
                    FROM agents a JOIN permissions p ON a.id = p.agent_id
                    WHERE a.active = 1 AND p.user_id = ? ORDER BY a.name''', (g.usuario['id'],)).fetchall()
        return jsonify([dict(agente, shares=compartilhamentos_do_agente(agente),
                             online=time.time() - agente['last_seen'] < 15) for agente in agentes])

    @aplicacao.get('/api/agents/<identificador>/shares')
    @exigir_usuario
    def listar_compartilhamentos(identificador):
        with banco() as conexao:
            agente = permitir(conexao, identificador)
        return jsonify(compartilhamentos_do_agente(agente))

    @aplicacao.post('/api/agents/<identificador>/revoke')
    @exigir_admin
    def revogar_agente(identificador):
        with banco() as conexao:
            permitir(conexao, identificador)
            conexao.execute('UPDATE agents SET active = 0 WHERE id = ?', (identificador,))
            conexao.execute('''UPDATE commands SET status = 'error', finished_at = ?, parameters = '{}',
                result = '{"message":"Agente revogado; confira operações que já estavam em execução."}'
                WHERE agent_id = ? AND status IN ('pending', 'processing')''', (time.time(), identificador))
            ativas = conexao.execute(f'''SELECT id, storage FROM transfers WHERE agent_id = ?
                AND status IN ({",".join("?" * len(ESTADOS_ATIVOS))})''', (identificador, *ESTADOS_ATIVOS)).fetchall()
            for transferencia in ativas:
                encerrar_transferencia(conexao, transferencia['id'], 'error', 'Agente revogado.')
            auditar(conexao, g.usuario['name'], 'revogar_agente', identificador)
        for transferencia in ativas:
            armazenamento.remover(transferencia['storage'])
        return jsonify(ok=True)

    def enfileirar(conexao, agente, comando, caminho, parametros):
        if time.time() - agente['last_seen'] >= 15:
            abort(409, 'O computador está offline.')
        quantidade = conexao.execute("SELECT count(*) FROM commands WHERE agent_id = ? AND status IN ('pending','processing')", (agente['id'],)).fetchone()[0]
        if quantidade >= 20:
            abort(429, 'Fila cheia. Aguarde a conclusão das operações.')
        codigo = str(uuid.uuid4())
        conexao.execute('''INSERT INTO commands(id, agent_id, user_id, command, path, parameters, status, created_at)
            VALUES(?,?,?,?,?,?,'pending',?)''', (codigo, agente['id'], g.usuario['id'], comando, caminho, json.dumps(parametros), time.time()))
        auditar(conexao, g.usuario['name'], comando, agente['id'], codigo, f"{parametros['share_id']}:{caminho}")
        return codigo

    @aplicacao.post('/api/agents/<identificador>/commands')
    @exigir_usuario
    def criar_comando(identificador):
        comando, caminho, parametros = validar_comando(corpo())
        with banco() as conexao:
            conexao.execute('BEGIN IMMEDIATE')
            agente = permitir(conexao, identificador, comando in COMANDOS_ESCRITA)
            exigir_compartilhamento(agente, parametros['share_id'], comando in COMANDOS_ESCRITA)
            expirar_tudo(conexao)
            codigo = enfileirar(conexao, agente, comando, caminho, parametros)
        return jsonify(command_id=codigo), 201

    def tocar(conexao, transferencia):
        """Renova prazos: houve progresso real na transferência."""
        agora = time.time()
        conexao.execute('UPDATE transfers SET updated_at = ? WHERE id = ?', (agora, transferencia['id']))
        conexao.execute("UPDATE commands SET updated_at = ? WHERE agent_id = ? AND status IN ('pending','processing')",
                        (agora, transferencia['agent_id']))

    @aplicacao.get('/api/agents/<identificador>/commands/next')
    def proximo_comando(identificador):
        with banco() as conexao:
            conexao.execute('BEGIN IMMEDIATE')
            autenticar_agente(conexao, identificador)
            expirar_tudo(conexao)
            if conexao.execute("SELECT id FROM commands WHERE agent_id = ? AND status = 'processing'", (identificador,)).fetchone():
                return jsonify(command=None)
            while True:
                comando = conexao.execute("SELECT * FROM commands WHERE agent_id = ? AND status = 'pending' ORDER BY created_at LIMIT 1", (identificador,)).fetchone()
                if not comando:
                    return jsonify(command=None)
                usuario = conexao.execute('SELECT role FROM users WHERE id = ?', (comando['user_id'],)).fetchone()
                permissao = conexao.execute('SELECT can_write FROM permissions WHERE user_id = ? AND agent_id = ?',
                                            (comando['user_id'], identificador)).fetchone()
                motivo = None
                if not (usuario and (usuario['role'] == 'admin' or (permissao and
                        (comando['command'] not in COMANDOS_ESCRITA or permissao['can_write'])))):
                    motivo = 'Permissão removida antes da execução.'
                transferencia = None
                if motivo is None and comando['command'] in {'upload', 'download'}:
                    transferencia = conexao.execute('SELECT * FROM transfers WHERE command_id = ?', (comando['id'],)).fetchone()
                    esperado = 'ready' if comando['command'] == 'upload' else 'created'
                    if not transferencia or transferencia['status'] != esperado:
                        motivo = 'Transferência cancelada ou expirada antes da execução.'
                if motivo is None:
                    break
                conexao.execute('''UPDATE commands SET status = 'error', parameters = '{}', finished_at = ?,
                    result = ? WHERE id = ?''', (time.time(), json.dumps({'message': motivo}), comando['id']))
                if transferencia and transferencia['status'] in ESTADOS_ATIVOS:
                    encerrar_transferencia(conexao, transferencia['id'], 'error', motivo)
                auditar(conexao, 'servidor', 'permissao_removida', identificador, comando['id'], motivo)
            agora = time.time()
            conexao.execute("UPDATE commands SET status = 'processing', started_at = ?, updated_at = ? WHERE id = ?",
                            (agora, agora, comando['id']))
            if transferencia:
                conexao.execute("UPDATE transfers SET status = 'processing', updated_at = ? WHERE id = ?",
                                (agora, transferencia['id']))
            return jsonify(id=comando['id'], command=comando['command'], path=comando['path'], **json.loads(comando['parameters']))

    def concluir_transferencia(conexao, transferencia, estado, resultado, resumo_servidor):
        """Confere integridade antes de marcar a transferência como concluída."""
        identificador = transferencia['id']
        if transferencia['status'] not in {'processing', 'receiving'}:
            if transferencia['direction'] == 'upload' and estado == 'done':
                return 'done', {'message': 'O agente gravou o arquivo antes do cancelamento ser processado.',
                                'path': transferencia['path']}
            return 'error', {'message': transferencia['error'] or 'Transferência cancelada ou expirada.'}
        if estado == 'error':
            encerrar_transferencia(conexao, identificador, 'error', str(resultado.get('message', 'Falha no agente.'))[:500])
            return estado, resultado
        if transferencia['direction'] == 'upload':
            if (transferencia['status'] != 'processing' or resultado.get('sha256') != transferencia['sha256']
                    or resultado.get('size') != transferencia['size']):
                mensagem = 'O agente informou tamanho ou SHA-256 divergente; o arquivo não foi confirmado.'
                encerrar_transferencia(conexao, identificador, 'error', mensagem)
                return 'error', {'message': mensagem}
        else:
            recebidos = conexao.execute('SELECT count(*), COALESCE(SUM(size), 0) FROM transfer_chunks WHERE transfer_id = ?',
                                        (identificador,)).fetchone()
            tamanho = transferencia['size']
            if (transferencia['status'] != 'receiving' or tamanho is None
                    or tuple(recebidos) != (total_chunks(tamanho, transferencia['chunk_size']), tamanho)
                    or resultado.get('size') != tamanho or resumo_servidor is None
                    or resumo_servidor != resultado.get('sha256')):
                mensagem = 'Integridade do download não confirmada (blocos ausentes ou SHA-256 divergente).'
                encerrar_transferencia(conexao, identificador, 'error', mensagem)
                return 'error', {'message': mensagem}
        agora = time.time()
        conexao.execute('''UPDATE transfers SET status = 'done', sha256 = ?, bytes_done = size, updated_at = ?,
            finished_at = ? WHERE id = ?''', (resultado['sha256'], agora, agora, identificador))
        conexao.execute('DELETE FROM transfer_chunks WHERE transfer_id = ?', (identificador,))
        return 'done', {'message': 'Arquivo transferido e verificado.', 'path': transferencia['path'],
                        'transfer_id': identificador, 'size': transferencia['size'], 'sha256': resultado['sha256']}

    @aplicacao.post('/api/commands/<codigo>/result')
    def receber_resultado(codigo):
        dados = corpo()
        if (not isinstance(dados.get('status'), str) or dados['status'] not in {'done', 'error'}
                or not isinstance(dados.get('result'), dict)):
            abort(400, 'Resultado inválido.')
        dados['result'].pop('content', None)
        if len(json.dumps(dados['result'])) > LIMITE_RESULTADO:
            abort(413, 'Resultado grande demais.')
        resumo_servidor = previa = None
        with banco() as conexao:
            comando = conexao.execute('SELECT * FROM commands WHERE id = ?', (codigo,)).fetchone()
            if comando:
                autenticar_agente(conexao, comando['agent_id'])
                previa = conexao.execute('SELECT * FROM transfers WHERE command_id = ?', (codigo,)).fetchone()
        if (previa and previa['direction'] == 'download' and previa['status'] == 'receiving'
                and dados['status'] == 'done' and previa['size'] is not None):
            try:  # SHA-256 calculado fora da transação para não bloquear o SQLite
                resumo_servidor = armazenamento.resumo(previa['storage'], previa['size'])
            except (OSError, ValueError):
                resumo_servidor = None
        remover = None
        with banco() as conexao:
            conexao.execute('BEGIN IMMEDIATE')
            expirar_tudo(conexao)
            comando = conexao.execute('SELECT * FROM commands WHERE id = ?', (codigo,)).fetchone()
            if not comando:
                abort(404, 'Comando não encontrado.')
            autenticar_agente(conexao, comando['agent_id'])
            if comando['status'] in {'done', 'error'}:
                return jsonify(ok=True, accepted=False)
            if comando['status'] != 'processing':
                abort(409, 'O comando ainda não foi entregue ao agente.')
            estado, resultado = dados['status'], dados['result']
            transferencia = conexao.execute('SELECT * FROM transfers WHERE command_id = ?', (codigo,)).fetchone()
            if transferencia:
                estado, resultado = concluir_transferencia(conexao, transferencia, estado, resultado, resumo_servidor)
                if transferencia['direction'] == 'upload' or estado == 'error':
                    remover = transferencia['storage']
            conexao.execute('''UPDATE commands SET status = ?, result = ?, finished_at = ?, parameters = '{}'
                WHERE id = ?''', (estado, json.dumps(resultado), time.time(), codigo))
            auditar(conexao, comando['agent_id'], estado, comando['agent_id'], codigo)
        if remover:
            armazenamento.remover(remover)
        return jsonify(ok=True, accepted=True)

    def consultar_comando(conexao, codigo):
        expirar_tudo(conexao)
        comando = conexao.execute('SELECT * FROM commands WHERE id = ?', (codigo,)).fetchone()
        if not comando:
            abort(404, 'Comando não encontrado ou removido após 24 horas.')
        permitir(conexao, comando['agent_id'])
        if comando['user_id'] != g.usuario['id'] and g.usuario['role'] != 'admin':
            abort(403, 'Este comando pertence a outro usuário.')
        return comando

    @aplicacao.get('/api/commands/<codigo>')
    @exigir_usuario
    def obter_comando(codigo):
        with banco() as conexao:
            comando = consultar_comando(conexao, codigo)
            resultado = json.loads(comando['result']) if comando['result'] else None
            if resultado:
                resultado.pop('content', None)
            return jsonify(id=comando['id'], agent_id=comando['agent_id'], command=comando['command'],
                           path=comando['path'], status=comando['status'], result=resultado)

    # ----- transferências por blocos -----------------------------------------------------
    def id_transferencia(identificador):
        if not PADRAO_UUID.fullmatch(identificador):
            abort(404, 'Transferência não encontrada.')
        return identificador

    def carregar_transferencia(conexao, identificador, escrita=False):
        expirar_tudo(conexao)
        transferencia = conexao.execute('SELECT * FROM transfers WHERE id = ?', (id_transferencia(identificador),)).fetchone()
        if not transferencia:
            abort(404, 'Transferência não encontrada ou removida.')
        permitir(conexao, transferencia['agent_id'], escrita)
        if transferencia['user_id'] != g.usuario['id'] and g.usuario['role'] != 'admin':
            abort(403, 'Esta transferência pertence a outro usuário.')
        return transferencia

    def transferencia_do_agente(conexao, identificador):
        transferencia = conexao.execute('SELECT * FROM transfers WHERE id = ?', (id_transferencia(identificador),)).fetchone()
        if not transferencia:
            abort(404, 'Transferência não encontrada.')
        autenticar_agente(conexao, transferencia['agent_id'])
        return transferencia

    def descrever_transferencia(conexao, transferencia):
        tamanho, bloco = transferencia['size'], transferencia['chunk_size']
        dados = {'transfer_id': transferencia['id'], 'direction': transferencia['direction'],
                 'share_id': transferencia['share_id'], 'path': transferencia['path'],
                 'name': transferencia['path'].split('/')[-1], 'size': tamanho, 'chunk_size': bloco,
                 'total_chunks': None if tamanho is None else total_chunks(tamanho, bloco),
                 'status': transferencia['status'], 'bytes_done': transferencia['bytes_done'],
                 'sha256': transferencia['sha256'], 'error': transferencia['error'],
                 'max_size': aplicacao.config['MAX_TRANSFER_SIZE']}
        if transferencia['direction'] == 'upload' and transferencia['status'] == 'receiving':
            dados['received'] = [linha[0] for linha in conexao.execute(
                'SELECT idx FROM transfer_chunks WHERE transfer_id = ? ORDER BY idx', (transferencia['id'],))]
        return dados

    def reservar_espaco(conexao, tamanho, ignorar=None):
        ocupado = conexao.execute(f'''SELECT COALESCE(SUM(size), 0) FROM transfers WHERE size IS NOT NULL
            AND id != ? AND (status IN ({",".join("?" * len(ESTADOS_ATIVOS))})
                             OR (status = 'done' AND direction = 'download'))''',
                                  (ignorar or '', *ESTADOS_ATIVOS)).fetchone()[0]
        if ocupado + tamanho > aplicacao.config['TRANSFER_QUOTA']:
            raise EspacoInsuficiente('A área temporária de transferências do servidor está cheia. Tente novamente mais tarde.')
        if armazenamento.livre() - tamanho < aplicacao.config['TRANSFER_MIN_FREE']:
            raise EspacoInsuficiente('Espaço em disco insuficiente no servidor para esta transferência.')

    @aplicacao.post('/api/agents/<identificador>/transfers')
    @exigir_usuario
    def criar_transferencia(identificador):
        dados = corpo()
        direcao = dados.get('direction')
        if direcao not in {'upload', 'download'}:
            abort(400, 'Direção de transferência inválida.')
        share_id = validar_compartilhamento(dados.get('share_id'))
        caminho = normalizar_caminho(dados.get('path', ''))
        if caminho == '.':
            abort(400, 'Selecione um arquivo.')
        limite, bloco = aplicacao.config['MAX_TRANSFER_SIZE'], aplicacao.config['TRANSFER_CHUNK_SIZE']
        upload = direcao == 'upload'
        tamanho = resumo = None
        if upload:
            tamanho = dados.get('size')
            if type(tamanho) is not int or tamanho < 0:
                abort(400, 'Informe o tamanho do arquivo em bytes.')
            if tamanho > limite:
                abort(413, f'O arquivo excede o limite de {formatar_bytes(limite)} por transferência.')
            resumo = validar_sha256(dados.get('sha256'))
        nome = None
        try:
            with banco() as conexao:
                conexao.execute('BEGIN IMMEDIATE')
                agente = permitir(conexao, identificador, upload)
                exigir_compartilhamento(agente, share_id, upload)
                expirar_tudo(conexao)
                if time.time() - agente['last_seen'] >= 15:
                    abort(409, 'O computador está offline.')
                ativas = f"status IN ({','.join('?' * len(ESTADOS_ATIVOS))})"
                if conexao.execute(f'SELECT count(*) FROM transfers WHERE user_id = ? AND {ativas}',
                                   (g.usuario['id'], *ESTADOS_ATIVOS)).fetchone()[0] >= aplicacao.config['TRANSFER_MAX_ACTIVE_USER']:
                    abort(429, 'Você já tem o máximo de transferências em andamento. Aguarde ou cancele uma delas.')
                if conexao.execute(f'SELECT count(*) FROM transfers WHERE agent_id = ? AND {ativas}',
                                   (identificador, *ESTADOS_ATIVOS)).fetchone()[0] >= aplicacao.config['TRANSFER_MAX_ACTIVE_AGENT']:
                    abort(429, 'Este computador já tem o máximo de transferências em andamento.')
                if upload:
                    reservar_espaco(conexao, tamanho)
                nome = armazenamento.criar()
                codigo_transferencia, agora = str(uuid.uuid4()), time.time()
                conexao.execute('''INSERT INTO transfers(id, agent_id, user_id, share_id, direction, path, size, sha256,
                    chunk_size, status, storage, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (codigo_transferencia, identificador, g.usuario['id'], share_id, direcao, caminho, tamanho, resumo,
                     bloco, 'receiving' if upload else 'created', nome, agora, agora))
                if not upload:
                    codigo = enfileirar(conexao, agente, 'download', caminho, {
                        'share_id': share_id, 'transfer_id': codigo_transferencia, 'chunk_size': bloco, 'max_size': limite})
                    conexao.execute('UPDATE transfers SET command_id = ? WHERE id = ?', (codigo, codigo_transferencia))
                auditar(conexao, g.usuario['name'], f'transferencia_{direcao}', identificador, codigo_transferencia,
                        f'{share_id}:{caminho}' + (f' ({tamanho} bytes)' if upload else ''))
                transferencia = conexao.execute('SELECT * FROM transfers WHERE id = ?', (codigo_transferencia,)).fetchone()
                return jsonify(descrever_transferencia(conexao, transferencia)), 201
        except BaseException:
            if nome:
                armazenamento.remover(nome)
            raise

    def receber_bloco(identificador, indice, direcao, estado, agente):
        """Recebe um bloco binário (navegador → upload; agente → download)."""
        with banco() as conexao:
            if agente:
                transferencia = transferencia_do_agente(conexao, identificador)
            else:
                transferencia = carregar_transferencia(conexao, identificador, escrita=True)
            if transferencia['direction'] != direcao or transferencia['status'] != estado:
                abort(409, 'A transferência não está aceitando blocos (cancelada, expirada ou em outro estado).')
            try:
                esperado = tamanho_do_chunk(indice, transferencia['size'], transferencia['chunk_size'])
            except (TypeError, ValueError):
                abort(400, 'Índice de bloco fora da faixa.')
            existente = conexao.execute('SELECT sha256 FROM transfer_chunks WHERE transfer_id = ? AND idx = ?',
                                        (identificador, indice)).fetchone()
        if request.content_length is not None and request.content_length != esperado:
            abort(413 if request.content_length > esperado else 400,
                  f'Tamanho do bloco incorreto: esperado {esperado} bytes.')
        informado = validar_sha256(request.headers.get('X-Chunk-SHA256'))
        if existente:
            resumo = armazenamento.resumir_fluxo(request.stream, esperado)
            if resumo != existente['sha256']:
                abort(409, 'Este bloco já foi recebido com conteúdo diferente.')
        else:
            resumo = armazenamento.gravar(transferencia['storage'], indice * transferencia['chunk_size'],
                                          request.stream, esperado)
        if informado and informado != resumo:
            abort(400, 'SHA-256 do bloco não confere. Reenvie o bloco.')
        with banco() as conexao:
            conexao.execute('BEGIN IMMEDIATE')
            atual = conexao.execute('SELECT * FROM transfers WHERE id = ?', (identificador,)).fetchone()
            if not atual or atual['status'] != estado:
                abort(409, 'A transferência foi cancelada ou expirou.')
            conexao.execute('INSERT OR IGNORE INTO transfer_chunks VALUES(?,?,?,?)', (identificador, indice, esperado, resumo))
            registrado = conexao.execute('SELECT sha256 FROM transfer_chunks WHERE transfer_id = ? AND idx = ?',
                                         (identificador, indice)).fetchone()['sha256']
            if registrado != resumo:
                abort(409, 'Este bloco já foi recebido com conteúdo diferente.')
            conexao.execute('''UPDATE transfers SET bytes_done = (SELECT COALESCE(SUM(size), 0) FROM transfer_chunks
                WHERE transfer_id = ?) WHERE id = ?''', (identificador, identificador))
            tocar(conexao, atual)
            atual = conexao.execute('SELECT * FROM transfers WHERE id = ?', (identificador,)).fetchone()
            return {'index': indice, 'size': esperado, 'sha256': resumo, 'bytes_done': atual['bytes_done'],
                    'status': atual['status']}

    @aplicacao.put('/api/transfers/<identificador>/chunks/<int:indice>')
    @exigir_usuario
    def enviar_bloco(identificador, indice):
        return jsonify(receber_bloco(identificador, indice, 'upload', 'receiving', agente=False))

    @aplicacao.get('/api/transfers/<identificador>')
    @exigir_usuario
    def obter_transferencia(identificador):
        with banco() as conexao:
            return jsonify(descrever_transferencia(conexao, carregar_transferencia(conexao, identificador)))

    @aplicacao.post('/api/transfers/<identificador>/finalize')
    @exigir_usuario
    def finalizar_transferencia(identificador):
        with banco() as conexao:
            transferencia = carregar_transferencia(conexao, identificador, escrita=True)
            if transferencia['direction'] != 'upload' or transferencia['status'] != 'receiving':
                abort(409, 'A transferência não está aguardando finalização.')
            blocos = conexao.execute('SELECT idx, size, sha256 FROM transfer_chunks WHERE transfer_id = ? ORDER BY idx',
                                     (identificador,)).fetchall()
        tamanho, bloco = transferencia['size'], transferencia['chunk_size']
        esperado = total_chunks(tamanho, bloco)
        if len(blocos) != esperado or sum(linha['size'] for linha in blocos) != tamanho:
            abort(409, f'Faltam blocos: recebidos {len(blocos)} de {esperado}. Reenvie os blocos ausentes.')
        try:
            resumo = armazenamento.verificar(transferencia['storage'], tamanho, bloco,
                                             [linha['sha256'] for linha in blocos])
        except (OSError, ValueError):
            resumo = None
        if resumo is None or (transferencia['sha256'] and resumo != transferencia['sha256']):
            with banco() as conexao:
                encerrar_transferencia(conexao, identificador, 'error', 'SHA-256 final divergente; envio descartado.')
            armazenamento.remover(transferencia['storage'])
            abort(409, 'SHA-256 do arquivo completo não confere. O envio foi descartado; tente novamente.')
        with banco() as conexao:
            conexao.execute('BEGIN IMMEDIATE')
            atual = carregar_transferencia(conexao, identificador, escrita=True)
            if atual['status'] != 'receiving':
                abort(409, 'A transferência foi cancelada ou expirou.')
            agente = permitir(conexao, atual['agent_id'], True)
            exigir_compartilhamento(agente, atual['share_id'], True)
            codigo = enfileirar(conexao, agente, 'upload', atual['path'], {
                'share_id': atual['share_id'], 'transfer_id': identificador, 'chunk_size': bloco,
                'size': tamanho, 'sha256': resumo})
            conexao.execute('''UPDATE transfers SET status = 'ready', sha256 = ?, command_id = ?, updated_at = ?
                WHERE id = ?''', (resumo, codigo, time.time(), identificador))
            return jsonify(descrever_transferencia(conexao, conexao.execute(
                'SELECT * FROM transfers WHERE id = ?', (identificador,)).fetchone()))

    @aplicacao.post('/api/transfers/<identificador>/cancel')
    @exigir_usuario
    def cancelar_transferencia(identificador):
        with banco() as conexao:
            conexao.execute('BEGIN IMMEDIATE')
            transferencia = carregar_transferencia(conexao, identificador)
            if transferencia['status'] not in ESTADOS_ATIVOS:
                abort(409, 'A transferência já foi encerrada.')
            encerrar_transferencia(conexao, identificador, 'cancelled', 'Cancelada pelo usuário.')
            if transferencia['command_id']:
                conexao.execute('''UPDATE commands SET status = 'error', parameters = '{}', finished_at = ?,
                    result = '{"message":"Transferência cancelada pelo usuário."}' WHERE id = ? AND status = 'pending' ''',
                    (time.time(), transferencia['command_id']))
            auditar(conexao, g.usuario['name'], 'cancelar_transferencia', transferencia['agent_id'], identificador)
            resposta = descrever_transferencia(conexao, conexao.execute(
                'SELECT * FROM transfers WHERE id = ?', (identificador,)).fetchone())
        armazenamento.remover(transferencia['storage'])
        return jsonify(resposta)

    @aplicacao.get('/api/transfers/<identificador>/download')
    @exigir_usuario
    def baixar_transferencia(identificador):
        with banco() as conexao:
            transferencia = carregar_transferencia(conexao, identificador)
            if transferencia['direction'] != 'download' or transferencia['status'] != 'done':
                abort(409, 'Download ainda não disponível.')
            auditar(conexao, g.usuario['name'], 'entregar_download', transferencia['agent_id'], identificador,
                    f"{transferencia['share_id']}:{transferencia['path']}")
        caminho = armazenamento.caminho(transferencia['storage'])
        if not caminho.exists():
            abort(410, 'O arquivo temporário expirou. Solicite o download novamente.')
        return send_file(caminho, as_attachment=True, download_name=transferencia['path'].split('/')[-1],
                         mimetype='application/octet-stream', conditional=True, max_age=0)

    # ----- rotas exclusivas do agente (Bearer próprio, vinculado à transferência) ----------
    @aplicacao.get('/api/agent/transfers/<identificador>/chunks/<int:indice>')
    def agente_baixar_bloco(identificador, indice):
        with banco() as conexao:
            conexao.execute('BEGIN IMMEDIATE')
            transferencia = transferencia_do_agente(conexao, identificador)
            if transferencia['direction'] != 'upload' or transferencia['status'] != 'processing':
                abort(409, 'A transferência foi cancelada ou não está em processamento.')
            try:
                esperado = tamanho_do_chunk(indice, transferencia['size'], transferencia['chunk_size'])
            except ValueError:
                abort(400, 'Índice de bloco fora da faixa.')
            registro = conexao.execute('SELECT sha256 FROM transfer_chunks WHERE transfer_id = ? AND idx = ?',
                                       (identificador, indice)).fetchone()
            if not registro:
                abort(409, 'Bloco não disponível.')
            tocar(conexao, transferencia)
        try:
            dados = armazenamento.ler(transferencia['storage'], indice * transferencia['chunk_size'], esperado)
        except (OSError, ValueError):
            abort(409, 'A transferência foi cancelada ou o temporário foi removido.')
        return Response(dados, mimetype='application/octet-stream', headers={'X-Chunk-SHA256': registro['sha256']})

    @aplicacao.post('/api/agent/transfers/<identificador>/begin')
    def agente_iniciar_download(identificador):
        tamanho = corpo().get('size')
        with banco() as conexao:
            conexao.execute('BEGIN IMMEDIATE')
            transferencia = transferencia_do_agente(conexao, identificador)
            if transferencia['direction'] != 'download' or transferencia['status'] != 'processing':
                abort(409, 'A transferência foi cancelada ou não está em processamento.')
            limite = aplicacao.config['MAX_TRANSFER_SIZE']
            if type(tamanho) is not int or tamanho < 0:
                abort(400, 'Tamanho inválido.')
            if tamanho > limite:
                abort(413, f'O arquivo excede o limite de {formatar_bytes(limite)} por transferência.')
            reservar_espaco(conexao, tamanho, transferencia['id'])
            conexao.execute("UPDATE transfers SET size = ?, status = 'receiving' WHERE id = ?", (tamanho, identificador))
            tocar(conexao, transferencia)
            return jsonify(ok=True, chunk_size=transferencia['chunk_size'],
                           total_chunks=total_chunks(tamanho, transferencia['chunk_size']))

    @aplicacao.put('/api/agent/transfers/<identificador>/chunks/<int:indice>')
    def agente_enviar_bloco(identificador, indice):
        return jsonify(receber_bloco(identificador, indice, 'download', 'receiving', agente=True))

    @aplicacao.get('/api/audit')
    @exigir_admin
    def listar_auditoria():
        with banco() as conexao:
            return jsonify([dict(linha) for linha in conexao.execute('SELECT * FROM audit ORDER BY id DESC LIMIT 200')])

    return aplicacao


def validar_nome(nome):
    if not isinstance(nome, str) or not 3 <= len(nome.strip()) <= 50:
        raise ValueError('O usuário deve ter entre 3 e 50 caracteres.')
    return nome.strip()


def preparar_administrador(aplicacao, redefinir=False):
    with conectar(aplicacao.config['DATABASE']) as conexao:
        if not redefinir and conexao.execute('SELECT id FROM users LIMIT 1').fetchone():
            return
        nome = validar_nome(os.getenv('REMOTE_EXPLORER_ADMIN') or input('Nome do administrador: '))
        conexao.execute('''INSERT INTO users(name, password_hash, role, created_at) VALUES(?,?,'admin',?)
            ON CONFLICT(name) DO UPDATE SET password_hash = excluded.password_hash, role = 'admin' ''',
            (nome, SEM_SENHA, time.time()))
        auditar(conexao, 'console_local', 'configurar_admin', detalhe=nome)


if __name__ == '__main__':
    aplicacao = criar_aplicacao()
    try:
        preparar_administrador(aplicacao, '--redefinir-admin' in sys.argv)
        certificado = os.getenv('REMOTE_EXPLORER_TLS_CERT')
        chave = os.getenv('REMOTE_EXPLORER_TLS_KEY')
        if bool(certificado) != bool(chave):
            raise ValueError('Configure o certificado e a chave TLS juntos.')
        aplicacao.run(host=os.getenv('REMOTE_EXPLORER_HOST', '0.0.0.0'),
                      port=int(os.getenv('REMOTE_EXPLORER_PORT', '5000')), debug=False,
                      ssl_context=(certificado, chave) if certificado else None)
    except (ValueError, EOFError) as erro:
        raise SystemExit(str(erro))
