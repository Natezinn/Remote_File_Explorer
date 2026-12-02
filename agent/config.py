import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from comum.protocolo import COMPARTILHAMENTO_PADRAO


def caminho_configuracao():
    pasta = Path(os.getenv('LOCALAPPDATA', Path.home() / '.config')) / 'RemoteFileExplorer'
    return Path(os.getenv('REMOTE_EXPLORER_CONFIG', pasta / 'agent_config.json')).expanduser().absolute()


def pasta_demonstracao():
    return Path.home() / 'RemoteExplorerDemo'


def ler_configuracao(caminho):
    if caminho.exists():
        dados = json.loads(caminho.read_text(encoding='utf-8'))
        if not isinstance(dados, dict):
            raise ValueError('O arquivo de configuração deve conter um objeto JSON.')
        return dados
    return {}


def salvar_configuracao(caminho, dados):
    caminho.parent.mkdir(parents=True, exist_ok=True)
    temporario = caminho.with_suffix('.tmp')
    with temporario.open('w', encoding='utf-8') as arquivo:
        json.dump(dados, arquivo, ensure_ascii=False, indent=2)
        arquivo.flush()
        os.fsync(arquivo.fileno())
    temporario.chmod(0o600)
    temporario.replace(caminho)


def compartilhamento_legado(raiz):
    """Converte a configuração antiga (``root``) em um compartilhamento ``default``.

    Nunca habilita raiz de disco: ``allow_volume_root`` só é gravado pela janela do agente
    após confirmação explícita do dono do computador."""
    raiz = str(raiz)
    demonstracao = Path(raiz).expanduser().absolute() == pasta_demonstracao().absolute()
    return {'id': COMPARTILHAMENTO_PADRAO, 'label': 'Pasta compartilhada', 'path': raiz,
            'mode': 'read_write', 'allow_volume_root': False, 'demo': demonstracao}


def obter_compartilhamentos(dados):
    raiz_ambiente = os.getenv('REMOTE_EXPLORER_ROOT')
    if raiz_ambiente:
        return [compartilhamento_legado(raiz_ambiente)]
    if 'shares' in dados:
        return dados['shares']
    return [compartilhamento_legado(dados.get('root') or pasta_demonstracao())]


def obter_opcoes(dados):
    servidor = os.getenv('REMOTE_EXPLORER_SERVER', dados.get('server', 'http://127.0.0.1:5000')).rstrip('/')
    partes = urlsplit(servidor)
    if (partes.scheme not in {'http', 'https'} or not partes.hostname or partes.username
            or partes.password or partes.path or partes.query or partes.fragment):
        raise ValueError('Informe um endereço HTTP/HTTPS sem usuário, senha ou caminho adicional.')
    certificado = os.getenv('REMOTE_EXPLORER_CA', dados.get('ca', ''))
    convite = os.getenv('REMOTE_EXPLORER_ENROLLMENT', dados.get('enrollment_token', ''))
    return servidor, obter_compartilhamentos(dados), certificado or True, convite
