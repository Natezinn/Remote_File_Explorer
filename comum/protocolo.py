"""Regras compartilhadas entre servidor e agente.

Os comandos trafegam como JSON pequeno (metadados). O conteúdo de arquivos
NUNCA trafega dentro dos comandos: uploads e downloads usam transferências
binárias por blocos identificadas por ``transfer_id``.
"""
import os
import re
from pathlib import PurePosixPath

KIB = 1024
MIB = 1024 * KIB
GIB = 1024 * MIB

CHUNK_PADRAO = 4 * MIB
CHUNK_MINIMO = 64 * KIB
CHUNK_MAXIMO = 8 * MIB
TRANSFERENCIA_PADRAO = 1 * GIB
TRANSFERENCIA_MINIMA = 1 * MIB
TRANSFERENCIA_TETO = 64 * GIB

PAGINA_PADRAO = 500
PAGINA_MAXIMA = 1000

COMANDOS_LEITURA = {'list_dir', 'search', 'download'}
COMANDOS_ESCRITA = {'upload', 'mkdir', 'rename', 'move', 'copy', 'delete'}
COMANDOS_TRANSFERENCIA = {'upload', 'download'}
COMANDOS = COMANDOS_LEITURA | COMANDOS_ESCRITA
MODOS = {'read', 'read_write'}
COMPARTILHAMENTO_PADRAO = 'default'

NOMES_RESERVADOS = {'CON', 'PRN', 'AUX', 'NUL', 'CONIN$', 'CONOUT$'} | {
    f'{prefixo}{numero}' for prefixo in ('COM', 'LPT') for numero in range(0, 10)
}
PADRAO_COMPARTILHAMENTO = re.compile(r'^[a-z0-9][a-z0-9_-]{0,31}$')
PADRAO_UUID = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$')
PADRAO_SHA256 = re.compile(r'^[0-9a-f]{64}$')


def inteiro_do_ambiente(nome, padrao, minimo, maximo):
    valor = os.getenv(nome)
    if valor in (None, ''):
        return padrao
    try:
        numero = int(valor)
    except ValueError as erro:
        raise ValueError(f'{nome} deve ser um número inteiro de bytes.') from erro
    if not minimo <= numero <= maximo:
        raise ValueError(f'{nome} deve ficar entre {minimo} e {maximo} bytes.')
    return numero


def tamanho_chunk_configurado():
    return inteiro_do_ambiente('REMOTE_EXPLORER_CHUNK_SIZE', CHUNK_PADRAO, CHUNK_MINIMO, CHUNK_MAXIMO)


def limite_transferencia_configurado():
    return inteiro_do_ambiente('REMOTE_EXPLORER_MAX_TRANSFER_SIZE', TRANSFERENCIA_PADRAO,
                               TRANSFERENCIA_MINIMA, TRANSFERENCIA_TETO)


def formatar_bytes(tamanho):
    for unidade, divisor in (('GiB', GIB), ('MiB', MIB), ('KiB', KIB)):
        if tamanho >= divisor:
            return f'{tamanho / divisor:.1f} {unidade}'.replace('.0 ', ' ')
    return f'{tamanho} B'


def total_chunks(tamanho, chunk):
    return (tamanho + chunk - 1) // chunk


def tamanho_do_chunk(indice, tamanho, chunk):
    """Tamanho exato esperado para o bloco ``indice`` (ValueError se fora da faixa)."""
    quantidade = total_chunks(tamanho, chunk)
    if type(indice) is not int or not 0 <= indice < quantidade:
        raise ValueError('Índice de bloco fora da faixa.')
    return chunk if indice < quantidade - 1 else tamanho - chunk * (quantidade - 1)


def validar_compartilhamento(valor):
    if not isinstance(valor, str) or not PADRAO_COMPARTILHAMENTO.fullmatch(valor):
        raise ValueError('Compartilhamento inválido.')
    return valor


def validar_transferencia(valor):
    if not isinstance(valor, str) or not PADRAO_UUID.fullmatch(valor):
        raise ValueError('Identificador de transferência inválido.')
    return valor


def validar_sha256(valor, obrigatorio=False):
    if valor in (None, '') and not obrigatorio:
        return None
    if not isinstance(valor, str) or not PADRAO_SHA256.fullmatch(valor.lower()):
        raise ValueError('SHA-256 inválido.')
    return valor.lower()


def validar_inteiro(valor, minimo, maximo, mensagem):
    if type(valor) is not int or not minimo <= valor <= maximo:
        raise ValueError(mensagem)
    return valor


def normalizar_caminho(caminho):
    """Aceita apenas caminhos relativos ao compartilhamento, sem UNC, unidade, ADS ou ``..``."""
    if not isinstance(caminho, str) or len(caminho) > 1000:
        raise ValueError('Caminho inválido ou muito longo.')
    caminho = caminho.replace('\\', '/')
    if caminho.startswith('/') or any(ord(letra) < 32 for letra in caminho):
        raise ValueError('Utilize um caminho relativo à pasta compartilhada.')
    partes = caminho.split('/')
    for parte in partes:
        if parte == '..':
            raise ValueError('Não é permitido sair da pasta compartilhada.')
        if parte in ('', '.'):
            continue
        if (any(letra in parte for letra in ':*?"<>|') or parte.endswith((' ', '.'))
                or parte.split('.')[0].upper() in NOMES_RESERVADOS):
            raise ValueError('O caminho contém um nome de arquivo não permitido.')
    return str(PurePosixPath(caminho or '.'))


def validar_comando(dados, transferencia=False):
    """Valida um comando. ``transferencia=True`` só é usado pelo agente, para comandos
    ``upload``/``download`` gerados pelo servidor com ``transfer_id``."""
    if (not isinstance(dados, dict) or not isinstance(dados.get('command'), str)
            or dados['command'] not in COMANDOS):
        raise ValueError('Comando não permitido.')
    comando = dados['command']
    caminho = normalizar_caminho(dados.get('path', '.'))
    parametros = {'share_id': validar_compartilhamento(dados.get('share_id', COMPARTILHAMENTO_PADRAO))}
    if comando in COMANDOS_ESCRITA and caminho == '.':
        raise ValueError('A raiz compartilhada não pode ser alterada.')
    if comando in COMANDOS_TRANSFERENCIA:
        if not transferencia:
            raise ValueError('Uploads e downloads usam transferências por blocos (/api/agents/<id>/transfers).')
        parametros['transfer_id'] = validar_transferencia(dados.get('transfer_id'))
        parametros['chunk_size'] = validar_inteiro(dados.get('chunk_size'), CHUNK_MINIMO, CHUNK_MAXIMO,
                                                   'Tamanho de bloco inválido.')
        if comando == 'upload':
            parametros['size'] = validar_inteiro(dados.get('size'), 0, TRANSFERENCIA_TETO, 'Tamanho inválido.')
            parametros['sha256'] = validar_sha256(dados.get('sha256'), obrigatorio=True)
        else:
            parametros['max_size'] = validar_inteiro(dados.get('max_size'), 0, TRANSFERENCIA_TETO,
                                                     'Limite de transferência inválido.')
    if comando in {'rename', 'move', 'copy'}:
        destino = normalizar_caminho(dados.get('destination', ''))
        if destino == '.' or destino == caminho:
            raise ValueError('Escolha um destino diferente da origem e da raiz.')
        if comando == 'rename' and PurePosixPath(destino).parent != PurePosixPath(caminho).parent:
            raise ValueError('Renomear deve preservar a pasta de origem. Utilize mover.')
        parametros['destination'] = destino
    if comando == 'search':
        consulta = dados.get('query', '')
        if not isinstance(consulta, str) or not 1 <= len(consulta.strip()) <= 100:
            raise ValueError('Informe entre 1 e 100 caracteres para pesquisar.')
        parametros['query'] = consulta.strip()
    if comando == 'list_dir':
        parametros['offset'] = validar_inteiro(dados.get('offset', 0), 0, 10_000_000, 'Posição de página inválida.')
        parametros['limit'] = validar_inteiro(dados.get('limit', PAGINA_PADRAO), 1, PAGINA_MAXIMA,
                                              'Tamanho de página inválido.')
    if comando == 'delete' and dados.get('confirmed') is not True:
        raise ValueError('A exclusão precisa ser confirmada.')
    if comando == 'delete':
        parametros['confirmed'] = True
    return comando, caminho, parametros
