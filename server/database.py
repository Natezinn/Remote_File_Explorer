import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

ESQUEMA = '''
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('admin', 'user')),
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS agents (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1, last_seen REAL NOT NULL, created_at REAL NOT NULL,
    shares TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS permissions (
    user_id INTEGER NOT NULL REFERENCES users(id),
    agent_id TEXT NOT NULL REFERENCES agents(id),
    can_write INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(user_id, agent_id)
);
CREATE TABLE IF NOT EXISTS enrollments (
    token_hash TEXT PRIMARY KEY, created_at REAL NOT NULL, expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS commands (
    id TEXT PRIMARY KEY, agent_id TEXT NOT NULL REFERENCES agents(id),
    user_id INTEGER NOT NULL REFERENCES users(id), command TEXT NOT NULL, path TEXT NOT NULL,
    parameters TEXT NOT NULL, status TEXT NOT NULL
        CHECK(status IN ('pending', 'processing', 'done', 'error')),
    result TEXT, created_at REAL NOT NULL, started_at REAL, finished_at REAL, updated_at REAL
);
CREATE INDEX IF NOT EXISTS commands_queue ON commands(agent_id, status, created_at);
CREATE TABLE IF NOT EXISTS transfers (
    id TEXT PRIMARY KEY, agent_id TEXT NOT NULL REFERENCES agents(id),
    user_id INTEGER NOT NULL REFERENCES users(id), command_id TEXT,
    share_id TEXT NOT NULL, direction TEXT NOT NULL CHECK(direction IN ('upload', 'download')),
    path TEXT NOT NULL, size INTEGER, sha256 TEXT, chunk_size INTEGER NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('created', 'receiving', 'ready', 'processing',
                                          'done', 'error', 'cancelled', 'expired')),
    bytes_done INTEGER NOT NULL DEFAULT 0, storage TEXT NOT NULL, error TEXT,
    created_at REAL NOT NULL, updated_at REAL NOT NULL, finished_at REAL
);
CREATE INDEX IF NOT EXISTS transfers_status ON transfers(status, updated_at);
CREATE INDEX IF NOT EXISTS transfers_command ON transfers(command_id);
CREATE TABLE IF NOT EXISTS transfer_chunks (
    transfer_id TEXT NOT NULL REFERENCES transfers(id) ON DELETE CASCADE,
    idx INTEGER NOT NULL, size INTEGER NOT NULL, sha256 TEXT NOT NULL,
    PRIMARY KEY(transfer_id, idx)
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY, created_at REAL NOT NULL, actor TEXT NOT NULL,
    action TEXT NOT NULL, agent_id TEXT, command_id TEXT, detail TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS login_attempts (address TEXT NOT NULL, created_at REAL NOT NULL);
'''

# Colunas adicionadas depois da primeira versão: migradas sem apagar dados existentes.
MIGRACOES = [
    ('agents', 'shares', "TEXT NOT NULL DEFAULT '[]'"),
    ('commands', 'updated_at', 'REAL'),
]

ESTADOS_ATIVOS = ('created', 'receiving', 'ready', 'processing')
ESTADOS_FINAIS = ('done', 'error', 'cancelled', 'expired')


@contextmanager
def conectar(caminho):
    conexao = sqlite3.connect(caminho, timeout=15)
    conexao.row_factory = sqlite3.Row
    conexao.execute('PRAGMA foreign_keys = ON')
    try:
        yield conexao
        conexao.commit()
    except BaseException:
        conexao.rollback()
        raise
    finally:
        conexao.close()


def inicializar(caminho):
    Path(caminho).parent.mkdir(parents=True, exist_ok=True)
    with conectar(caminho) as conexao:
        conexao.execute('PRAGMA journal_mode = WAL')
        conexao.executescript(ESQUEMA)
        for tabela, coluna, definicao in MIGRACOES:
            colunas = {linha['name'] for linha in conexao.execute(f'PRAGMA table_info({tabela})')}
            if coluna not in colunas:
                conexao.execute(f'ALTER TABLE {tabela} ADD COLUMN {coluna} {definicao}')


def auditar(conexao, ator, acao, agente=None, comando=None, detalhe=''):
    conexao.execute(
        'INSERT INTO audit(created_at, actor, action, agent_id, command_id, detail) VALUES(?,?,?,?,?,?)',
        (time.time(), ator, acao, agente, comando, detalhe[:1000]),
    )


def encerrar_transferencia(conexao, transferencia, estado, mensagem=None):
    conexao.execute('''UPDATE transfers SET status = ?, error = ?, updated_at = ?, finished_at = ?
        WHERE id = ?''', (estado, mensagem, time.time(), time.time(), transferencia))
    conexao.execute('DELETE FROM transfer_chunks WHERE transfer_id = ?', (transferencia,))


def expirar(conexao, limites=None):
    """Expira comandos e transferências.

    Retorna os nomes internos de armazenamento que podem ser apagados do disco.
    Comandos em processamento só expiram por inatividade (``updated_at`` é renovado a cada
    bloco transferido) ou ao atingir a duração máxima, evitando cortar transferências longas."""
    limites = limites or {}
    pendente = limites.get('pending', 120)
    inatividade = limites.get('idle', 300)
    duracao = limites.get('max_duration', 6 * 3600)
    inatividade_transferencia = limites.get('transfer_idle', 900)
    retencao = limites.get('retention', 3600)
    agora = time.time()
    vencidos = conexao.execute('''SELECT id, agent_id FROM commands
        WHERE (status = 'pending' AND COALESCE(updated_at, created_at) < ?)
           OR (status = 'processing' AND (COALESCE(updated_at, started_at) < ? OR started_at < ?))''',
                               (agora - pendente, agora - inatividade, agora - duracao)).fetchall()
    for comando in vencidos:
        conexao.execute('''UPDATE commands SET status = 'error', parameters = '{}',
            result = ?, finished_at = ? WHERE id = ?''',
            ('{"message":"Prazo expirado. Verifique a pasta antes de repetir a operação."}', agora, comando['id']))
        auditar(conexao, 'servidor', 'expiracao', comando['agent_id'], comando['id'])
    remover = []
    transferencias = conexao.execute(f'''SELECT t.id, t.agent_id, t.storage, t.status FROM transfers t
        LEFT JOIN commands c ON c.id = t.command_id
        WHERE (t.status IN ({",".join("?" * len(ESTADOS_ATIVOS))})
               AND (c.status = 'error' OR (t.command_id IS NULL AND t.updated_at < ?) OR t.created_at < ?))
           OR (t.status = 'done' AND t.direction = 'download' AND t.finished_at < ?)''',
        (*ESTADOS_ATIVOS, agora - inatividade_transferencia, agora - duracao, agora - retencao)).fetchall()
    for transferencia in transferencias:
        if transferencia['status'] == 'done':
            conexao.execute("UPDATE transfers SET status = 'expired' WHERE id = ?", (transferencia['id'],))
        else:
            encerrar_transferencia(conexao, transferencia['id'], 'expired',
                                   'Transferência expirada por inatividade ou prazo máximo.')
            auditar(conexao, 'servidor', 'transferencia_expirada', transferencia['agent_id'], transferencia['id'])
        remover.append(transferencia['storage'])
    conexao.execute("DELETE FROM commands WHERE finished_at < ?", (agora - 86400,))
    conexao.execute('''DELETE FROM transfers WHERE finished_at < ?
        AND NOT (status = 'done' AND direction = 'download')''', (agora - 86400,))
    conexao.execute('DELETE FROM enrollments WHERE expires_at < ?', (agora,))
    conexao.execute('DELETE FROM login_attempts WHERE created_at < ?', (agora - 60,))
    return remover
