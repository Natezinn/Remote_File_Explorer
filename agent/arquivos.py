"""Acesso ao sistema de arquivos local feito pelo agente.

Regras principais:
* cada compartilhamento tem uma raiz local que só o dono do computador configura;
* raiz de disco (``C:\\``) e pasta pessoal exigem consentimento local
  (``allow_volume_root``) e ficam obrigatoriamente em modo somente leitura;
* links simbólicos, junções, hard links, ``..``, UNC e ADS continuam bloqueados;
* credenciais do agente/servidor e diretórios de segredos conhecidos nunca são expostos;
* o agente revalida o modo do compartilhamento, mesmo que o servidor já tenha autorizado.
"""
import errno
import fnmatch
import hashlib
import os
import shutil
import stat
import time
from datetime import datetime, timezone
from pathlib import Path

from comum.protocolo import (COMANDOS_ESCRITA, COMANDOS_TRANSFERENCIA, COMPARTILHAMENTO_PADRAO, MODOS,
                             PADRAO_COMPARTILHAMENTO, TRANSFERENCIA_PADRAO, formatar_bytes, normalizar_caminho,
                             tamanho_do_chunk, total_chunks, validar_comando)

ATRIBUTO_REPARSE = 0x400
LIMITE_VARREDURA = 100_000
MAXIMO_COMPARTILHAMENTOS = 20
NOMES_SENSIVEIS = (
    'agent_config.json', 'agent_config.tmp', 'agent_config.lock', 'session.key', 'explorer.db',
    'explorer.db-wal', 'explorer.db-shm', '*.pem', '*.key', '*.pfx', '*.p12', '*.kdbx', '*.ppk',
    'id_rsa*', 'id_dsa*', 'id_ecdsa*', 'id_ed25519*', '.env', '.env.*', '.git-credentials', '.netrc',
    '_netrc', '.pgpass', 'credentials.json', 'ntuser.dat*', 'usrclass.dat*',
)


class AcessoNegado(PermissionError):
    """Bloqueio decidido pelo próprio agente (mensagem segura para o navegador)."""


def verificar_entrada(caminho):
    atributos = caminho.lstat()
    if (stat.S_ISLNK(atributos.st_mode)
            or getattr(atributos, 'st_file_attributes', 0) & ATRIBUTO_REPARSE
            or (stat.S_ISREG(atributos.st_mode) and atributos.st_nlink > 1)):
        raise AcessoNegado('Links simbólicos, junções e arquivos com hard links não são permitidos.')
    if not (stat.S_ISREG(atributos.st_mode) or stat.S_ISDIR(atributos.st_mode)):
        raise AcessoNegado('Tipo de arquivo não permitido.')
    return atributos


def nome_sensivel(nome):
    nome = nome.casefold()
    return any(fnmatch.fnmatchcase(nome, padrao) for padrao in NOMES_SENSIVEIS)


def raiz_ampla(caminho):
    """Raiz de volume (C:\\, D:\\, /) ou a pasta pessoal inteira."""
    caminho = Path(caminho)
    return caminho == Path(caminho.anchor) or caminho == Path.home().resolve()


def caminho_unc(texto):
    return str(texto).replace('/', '\\').startswith('\\\\')


def caminhos_protegidos_padrao():
    """Diretórios de credenciais e dados internos que nunca são expostos."""
    casa = Path.home()
    local = Path(os.getenv('LOCALAPPDATA') or casa / 'AppData' / 'Local')
    roaming = Path(os.getenv('APPDATA') or casa / 'AppData' / 'Roaming')
    sistema = Path(os.getenv('SystemRoot') or 'C:/Windows')
    candidatos = [
        local / 'RemoteFileExplorer', casa / '.config' / 'RemoteFileExplorer',
        casa / '.ssh', casa / '.aws', casa / '.azure', casa / '.gnupg', casa / '.docker', casa / '.kube',
        casa / '.config' / 'gcloud', casa / '.config' / 'gh', casa / '.password-store',
        roaming / 'Microsoft' / 'Credentials', roaming / 'Microsoft' / 'Protect',
        roaming / 'Microsoft' / 'Crypto', roaming / 'Microsoft' / 'SystemCertificates',
        roaming / 'Microsoft' / 'Vault', local / 'Microsoft' / 'Credentials', local / 'Microsoft' / 'Vault',
        local / 'Google' / 'Chrome' / 'User Data', local / 'Microsoft' / 'Edge' / 'User Data',
        local / 'BraveSoftware', roaming / 'Mozilla' / 'Firefox' / 'Profiles', roaming / 'Opera Software',
        roaming / 'Microsoft' / 'Windows' / 'Recent', sistema / 'System32' / 'config',
        Path(__file__).resolve().parents[1] / 'server' / 'data',
    ]
    for variavel in ('REMOTE_EXPLORER_DATA', 'REMOTE_EXPLORER_TRANSFER_DIR'):
        if os.getenv(variavel):
            candidatos.append(Path(os.environ[variavel]))
    for extra in os.getenv('REMOTE_EXPLORER_PROTECTED', '').split(os.pathsep):
        if extra.strip():
            candidatos.append(Path(extra.strip()))
    return candidatos


def mensagem_erro(erro):
    """Converte exceções em mensagens seguras (sem caminhos absolutos do computador)."""
    if isinstance(erro, AcessoNegado):
        return str(erro)
    if isinstance(erro, PermissionError):
        return 'Acesso negado pelo Windows: a conta do agente não tem permissão para este item.' \
            if erro.errno is not None else str(erro)
    if isinstance(erro, FileExistsError):
        return str(erro) if erro.errno is None else 'O destino já existe. Nenhum arquivo foi substituído.'
    if isinstance(erro, FileNotFoundError):
        return str(erro) if erro.errno is None else 'Arquivo ou pasta não encontrado.'
    if isinstance(erro, OSError) and erro.errno == errno.ENOSPC:
        return 'Sem espaço livre no disco de destino.'
    if isinstance(erro, OSError) and erro.errno is not None:
        return f'O sistema de arquivos recusou a operação ({erro.strerror or erro.errno}).'
    return str(erro) or erro.__class__.__name__


def mover_sem_sobrescrever(origem, destino):
    if os.name == 'nt':
        os.rename(origem, destino)  # no Windows, falha se o destino já existir
    else:
        os.link(origem, destino)  # falha se o destino já existir (sem condição de corrida)
        os.unlink(origem)


class Explorador:
    def __init__(self, raiz, modo='read_write', permitir_raiz_volume=False, protegidos=()):
        if modo not in MODOS:
            raise ValueError('Modo de compartilhamento inválido.')
        if caminho_unc(raiz):
            raise ValueError('Caminhos de rede (UNC), como \\\\SERVIDOR\\C$, não são aceitos. '
                             'Compartilhe uma pasta ou unidade local deste computador.')
        raiz = Path(raiz).expanduser().absolute()
        for trecho in reversed((raiz, *raiz.parents)):
            if trecho.exists() or trecho.is_symlink():
                verificar_entrada(trecho)
        self.ampla = raiz_ampla(raiz.resolve() if raiz.exists() else raiz)
        if self.ampla:
            if not permitir_raiz_volume:
                raise ValueError('Compartilhar um disco inteiro ou a pasta pessoal exige confirmação local no '
                                 'agente. Use “Compartilhar disco inteiro” na janela do agente.')
            if modo != 'read':
                raise ValueError('Disco inteiro e pasta pessoal só podem ser compartilhados em modo somente leitura.')
            if not raiz.is_dir():
                raise ValueError('A unidade escolhida não existe ou não está acessível.')
        elif modo == 'read_write':
            raiz.mkdir(parents=True, exist_ok=True)
        elif not raiz.is_dir():
            raise ValueError('A pasta escolhida para leitura não existe.')
        self.raiz = raiz.resolve()
        self.modo = modo
        self.protegidos = tuple(sorted({Path(item).expanduser().absolute().resolve() for item in protegidos}))
        self.protegidos_exatos = {os.path.normcase(str(item)) for item in self.protegidos}
        if any(self.raiz.is_relative_to(item) for item in self.protegidos):
            raise ValueError('A pasta escolhida fica dentro de uma área de credenciais protegida e não pode ser compartilhada.')

    # ----- validação de caminhos ---------------------------------------------------------
    def protegido(self, caminho):
        if any(caminho.is_relative_to(item) for item in self.protegidos):
            return True
        return self.ampla and nome_sensivel(caminho.name)

    def protegido_rapido(self, caminho_texto, nome):
        """Versão barata para listagens: o diretório pai já foi validado."""
        return os.path.normcase(caminho_texto) in self.protegidos_exatos or (self.ampla and nome_sensivel(nome))

    def caminho_seguro(self, caminho):
        relativo = normalizar_caminho(caminho)
        atual = self.raiz
        verificar_entrada(atual)
        for parte in Path(relativo).parts:
            atual /= parte
            if self.protegido(atual):
                raise AcessoNegado('Item protegido: credenciais e dados internos não podem ser acessados remotamente.')
            if atual.exists() or atual.is_symlink():
                verificar_entrada(atual)
        resolvido = atual.resolve()
        if not resolvido.is_relative_to(self.raiz):
            raise AcessoNegado('O caminho está fora da pasta compartilhada.')
        if self.protegido(resolvido):
            raise AcessoNegado('Item protegido: credenciais e dados internos não podem ser acessados remotamente.')
        return resolvido

    def exigir_escrita(self):
        if self.modo != 'read_write':
            raise AcessoNegado('Este compartilhamento é somente leitura. Nenhuma alteração foi feita.')

    # ----- leitura -----------------------------------------------------------------------
    def descrever(self, caminho):
        atributos = verificar_entrada(caminho)
        pasta = stat.S_ISDIR(atributos.st_mode)
        return {'name': caminho.name, 'path': caminho.relative_to(self.raiz).as_posix(),
                'type': 'folder' if pasta else 'file', 'size': None if pasta else atributos.st_size,
                'modified': datetime.fromtimestamp(atributos.st_mtime, timezone.utc).isoformat()}

    def bloqueado(self, caminho, erro):
        return {'name': caminho.name, 'path': caminho.relative_to(self.raiz).as_posix(), 'type': 'blocked',
                'size': None, 'modified': None, 'reason': mensagem_erro(erro)}

    def listar(self, caminho, offset=0, limit=None):
        entradas, ocultos, truncado = [], 0, False
        with os.scandir(caminho) as iterador:
            for entrada in iterador:
                if len(entradas) >= LIMITE_VARREDURA:
                    truncado = True
                    break
                if self.protegido_rapido(entrada.path, entrada.name):
                    ocultos += 1
                    continue
                try:
                    pasta = entrada.is_dir(follow_symlinks=False)
                except OSError:
                    pasta = False
                entradas.append((not pasta, entrada.name.casefold(), entrada.name))
        entradas.sort()
        limit = len(entradas) if limit is None else limit
        itens, bloqueados = [], 0
        for _, _, nome in entradas[offset:offset + limit]:
            item = caminho / nome
            try:
                itens.append(self.descrever(item))
            except (OSError, ValueError) as erro:
                itens.append(self.bloqueado(item, erro))
                bloqueados += 1
        return {'path': caminho.relative_to(self.raiz).as_posix(), 'items': itens,
                'skipped': ocultos + bloqueados, 'total': len(entradas), 'offset': offset, 'limit': limit,
                'has_more': offset + limit < len(entradas), 'truncated': truncado}

    def percorrer(self, caminho):
        inicio, quantidade, tamanho = time.monotonic(), 0, 0
        pendentes = [caminho]
        while pendentes:
            atual = self.caminho_seguro(pendentes.pop().relative_to(self.raiz).as_posix())
            atributos = verificar_entrada(atual)
            quantidade += 1
            tamanho += atributos.st_size if stat.S_ISREG(atributos.st_mode) else 0
            if quantidade > 10000 or tamanho > TRANSFERENCIA_PADRAO or time.monotonic() - inicio > 60:
                raise ValueError('A operação excede 10.000 itens, 1 GiB ou 60 segundos de inspeção.')
            yield atual
            if stat.S_ISDIR(atributos.st_mode):
                with os.scandir(atual) as entradas:
                    for entrada in entradas:
                        pendentes.append(Path(entrada.path))
                        if len(pendentes) > 10000:
                            raise ValueError('A operação excede 10.000 itens.')

    def pesquisar(self, caminho, consulta):
        itens, pendentes, visitados, ignorados = [], [caminho], 0, 0
        inicio = time.monotonic()
        while pendentes and visitados < 10000 and len(itens) < 500 and time.monotonic() - inicio < 30:
            try:
                pasta = self.caminho_seguro(pendentes.pop().relative_to(self.raiz).as_posix())
                with os.scandir(pasta) as entradas:
                    for entrada in entradas:
                        visitados += 1
                        if self.protegido_rapido(entrada.path, entrada.name):
                            ignorados += 1
                            continue
                        try:
                            item = self.descrever(Path(entrada.path))
                            if consulta.casefold() in item['name'].casefold():
                                itens.append(item)
                            if item['type'] == 'folder':
                                pendentes.append(Path(entrada.path))
                        except OSError:
                            ignorados += 1
                        if visitados >= 10000 or len(itens) >= 500 or time.monotonic() - inicio >= 30:
                            break
            except OSError:
                ignorados += 1
        itens.sort(key=lambda item: (item['type'] != 'folder', item['path'].casefold()))
        return {'items': itens, 'path': caminho.relative_to(self.raiz).as_posix(), 'skipped': ignorados,
                'truncated': bool(pendentes) or visitados >= 10000 or len(itens) >= 500
                or time.monotonic() - inicio >= 30}

    # ----- comandos de metadados ---------------------------------------------------------
    def executar(self, dados):
        comando, relativo, parametros = validar_comando(dados)
        if comando in COMANDOS_ESCRITA:
            self.exigir_escrita()
        caminho = self.caminho_seguro(relativo)
        if comando == 'list_dir':
            return self.listar(caminho, parametros['offset'], parametros['limit'])
        if comando == 'search':
            return self.pesquisar(caminho, parametros['query'])
        if comando == 'mkdir':
            caminho.mkdir()
        elif comando in {'rename', 'move', 'copy'}:
            destino = self.caminho_seguro(parametros['destination'])
            if destino.exists():
                raise FileExistsError('O destino já existe. Nenhum arquivo foi substituído.')
            if not destino.parent.is_dir():
                raise ValueError('A pasta de destino deve existir.')
            if destino.is_relative_to(caminho):
                raise ValueError('O destino não pode ficar dentro da própria origem.')
            list(self.percorrer(caminho))
            if comando == 'copy':
                if caminho.is_dir():
                    shutil.copytree(caminho, destino)
                else:
                    with caminho.open('rb') as origem, destino.open('xb') as saida:
                        shutil.copyfileobj(origem, saida)
            else:
                caminho.rename(destino)
        elif comando == 'delete':
            list(self.percorrer(caminho))
            if caminho.is_dir():
                shutil.rmtree(caminho)
            else:
                caminho.unlink()
        return {'message': 'Operação concluída.', 'path': relativo}

    # ----- transferências por blocos -----------------------------------------------------
    def receber_upload(self, relativo, transfer_id, tamanho, sha256, chunk, obter_chunk, registrar_parcial=None):
        """Grava ``relativo`` a partir de blocos obtidos com ``obter_chunk(indice)``.

        Escreve em ``.<nome>.<id>.part`` na mesma pasta, confere tamanho e SHA-256 e só então
        renomeia, sem sobrescrever arquivo existente."""
        self.exigir_escrita()
        destino = self.caminho_seguro(relativo)
        if destino.exists() or destino.is_symlink():
            raise FileExistsError('O destino já existe. Nenhum arquivo foi substituído.')
        if not destino.parent.is_dir():
            raise ValueError('A pasta de destino deve existir.')
        if shutil.disk_usage(destino.parent).free < tamanho:
            raise OSError(errno.ENOSPC, 'Sem espaço livre no disco de destino.')
        parcial = destino.parent / f'.{destino.name}.{transfer_id}.part'
        if registrar_parcial:
            registrar_parcial(parcial)
        resumo, escritos = hashlib.sha256(), 0
        try:
            with parcial.open('xb') as arquivo:
                for indice in range(total_chunks(tamanho, chunk)):
                    dados = obter_chunk(indice)
                    if len(dados) != tamanho_do_chunk(indice, tamanho, chunk):
                        raise ValueError('O servidor entregou um bloco com tamanho inesperado.')
                    arquivo.write(dados)
                    resumo.update(dados)
                    escritos += len(dados)
                arquivo.flush()
                os.fsync(arquivo.fileno())
            if escritos != tamanho or resumo.hexdigest() != sha256:
                raise ValueError('Falha de integridade: tamanho ou SHA-256 do arquivo recebido não confere.')
            mover_sem_sobrescrever(parcial, destino)
        except BaseException:
            parcial.unlink(missing_ok=True)
            raise
        return {'message': 'Arquivo recebido e verificado.', 'path': relativo, 'size': escritos,
                'sha256': resumo.hexdigest()}

    def enviar_download(self, relativo, chunk, limite, iniciar, enviar_chunk):
        """Lê ``relativo`` em blocos fixos: ``iniciar(tamanho)`` e depois
        ``enviar_chunk(indice, dados, sha256_do_bloco)`` para cada bloco."""
        caminho = self.caminho_seguro(relativo)
        if not caminho.is_file():
            raise ValueError('Selecione um arquivo para baixar.')
        with caminho.open('rb') as arquivo:
            antes = os.fstat(arquivo.fileno())
            if not os.path.samestat(antes, verificar_entrada(caminho)):
                raise AcessoNegado('O arquivo foi substituído durante a abertura.')
            tamanho = antes.st_size
            if tamanho > limite:
                raise ValueError(f'O arquivo tem {formatar_bytes(tamanho)} e excede o limite de '
                                 f'{formatar_bytes(limite)} por transferência.')
            iniciar(tamanho)
            resumo = hashlib.sha256()
            for indice in range(total_chunks(tamanho, chunk)):
                dados = arquivo.read(tamanho_do_chunk(indice, tamanho, chunk))
                if len(dados) != tamanho_do_chunk(indice, tamanho, chunk):
                    raise ValueError('O arquivo foi alterado durante o download (tamanho mudou).')
                resumo.update(dados)
                enviar_chunk(indice, dados, hashlib.sha256(dados).hexdigest())
            depois = os.fstat(arquivo.fileno())
            if arquivo.read(1) or depois.st_size != tamanho or depois.st_mtime_ns != antes.st_mtime_ns:
                raise ValueError('O arquivo foi alterado durante o download. Tente novamente.')
        return {'message': 'Arquivo enviado ao servidor.', 'path': relativo, 'name': caminho.name,
                'size': tamanho, 'sha256': resumo.hexdigest()}

    def criar_demonstracao(self):
        if self.ampla or self.modo != 'read_write':
            return
        self.caminho_seguro('documentos').mkdir(exist_ok=True)
        try:
            with self.caminho_seguro('exemplo.txt').open('x', encoding='utf-8') as arquivo:
                arquivo.write('Arquivo criado para demonstração do Remote File Explorer.\n')
        except FileExistsError:
            pass


def validar_definicoes(definicoes):
    if not isinstance(definicoes, list) or not 1 <= len(definicoes) <= MAXIMO_COMPARTILHAMENTOS:
        raise ValueError(f'Configure entre 1 e {MAXIMO_COMPARTILHAMENTOS} compartilhamentos.')
    vistos, resultado = set(), []
    for item in definicoes:
        if not isinstance(item, dict):
            raise ValueError('Compartilhamento inválido na configuração.')
        identificador = item.get('id')
        if not isinstance(identificador, str) or not PADRAO_COMPARTILHAMENTO.fullmatch(identificador):
            raise ValueError('Use ids de compartilhamento com letras minúsculas, números, “-” ou “_”.')
        if identificador in vistos:
            raise ValueError(f'O id de compartilhamento “{identificador}” está repetido.')
        vistos.add(identificador)
        rotulo = item.get('label') or identificador
        if not isinstance(rotulo, str) or not 1 <= len(rotulo.strip()) <= 60:
            raise ValueError('O nome exibido do compartilhamento deve ter até 60 caracteres.')
        if not isinstance(item.get('path'), str) or not item['path'].strip():
            raise ValueError(f'Informe a pasta do compartilhamento “{identificador}”.')
        modo = item.get('mode', 'read')
        if modo not in MODOS:
            raise ValueError('Modo de compartilhamento deve ser read ou read_write.')
        resultado.append({'id': identificador, 'label': rotulo.strip(), 'path': item['path'].strip(),
                          'mode': modo, 'allow_volume_root': item.get('allow_volume_root') is True,
                          'demo': item.get('demo') is True})
    return resultado


class Compartilhamentos:
    """Gerencia um ``Explorador`` por compartilhamento autorizado localmente."""

    def __init__(self, definicoes, protegidos=()):
        self.definicoes = validar_definicoes(definicoes)
        self.exploradores = {}
        for item in self.definicoes:
            try:
                self.exploradores[item['id']] = Explorador(item['path'], item['mode'], item['allow_volume_root'],
                                                           protegidos)
            except (OSError, ValueError) as erro:
                raise ValueError(f'Compartilhamento “{item["label"]}”: {mensagem_erro(erro)}') from erro

    def resumo(self):
        """Somente o que o navegador pode ver: nunca o caminho local."""
        return [{'id': item['id'], 'label': item['label'], 'mode': item['mode']} for item in self.definicoes]

    def obter(self, identificador):
        explorador = self.exploradores.get(identificador)
        if explorador is None:
            raise AcessoNegado('Compartilhamento não autorizado neste computador.')
        return explorador

    @property
    def padrao(self):
        return self.exploradores.get(COMPARTILHAMENTO_PADRAO) or next(iter(self.exploradores.values()))

    def executar(self, dados):
        if dados.get('command') in COMANDOS_TRANSFERENCIA:
            raise ValueError('Transferências são executadas pelo fluxo de blocos.')
        return self.obter(dados.get('share_id', COMPARTILHAMENTO_PADRAO)).executar(dados)

    def criar_demonstracao(self):
        for item in self.definicoes:
            if item['demo']:
                self.exploradores[item['id']].criar_demonstracao()

    def descrever_local(self):
        linhas = []
        for item in self.definicoes:
            modo = 'somente leitura' if item['mode'] == 'read' else 'leitura e escrita'
            linhas.append(f"{item['label']} [{item['id']}]: {self.exploradores[item['id']].raiz} ({modo})")
        return linhas
