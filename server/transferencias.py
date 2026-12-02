"""Armazenamento temporário das transferências por blocos no servidor.

Cada transferência usa UM arquivo ``<nome-opaco>.part`` dentro de ``TRANSFER_DIR``.
O nome é gerado pelo servidor (``secrets.token_hex``) e nunca deriva do nome enviado
pelo navegador. Os blocos são gravados por deslocamento (``indice * chunk_size``),
então reenvios do mesmo bloco são idempotentes."""
import hashlib
import os
import re
import secrets
import shutil
import threading
from pathlib import Path

PADRAO_NOME = re.compile(r'^[0-9a-f]{32}$')
LEITURA = 1024 * 1024


class Armazenamento:
    def __init__(self, pasta):
        self.pasta = Path(pasta).absolute()
        self.pasta.mkdir(parents=True, exist_ok=True)
        try:
            self.pasta.chmod(0o700)
        except OSError:
            pass
        self.pasta = self.pasta.resolve()
        self._travas = {}
        self._trava_global = threading.Lock()

    def trava(self, nome):
        with self._trava_global:
            return self._travas.setdefault(nome, threading.Lock())

    def caminho(self, nome):
        if not isinstance(nome, str) or not PADRAO_NOME.fullmatch(nome):
            raise ValueError('Armazenamento temporário inválido.')
        caminho = self.pasta / f'{nome}.part'
        if caminho.parent != self.pasta:
            raise ValueError('Armazenamento temporário inválido.')
        return caminho

    def criar(self):
        nome = secrets.token_hex(16)
        with self.caminho(nome).open('xb'):
            pass
        return nome

    def gravar(self, nome, deslocamento, fluxo, esperado):
        """Lê exatamente ``esperado`` bytes de ``fluxo`` e grava em ``deslocamento``.

        Retorna o SHA-256 do bloco. Nunca mantém o bloco inteiro na memória além de 1 MiB."""
        resumo, recebidos = hashlib.sha256(), 0
        with self.trava(nome), self.caminho(nome).open('r+b') as arquivo:
            arquivo.seek(deslocamento)
            while recebidos <= esperado:
                pedaco = fluxo.read(min(LEITURA, esperado + 1 - recebidos))
                if not pedaco:
                    break
                recebidos += len(pedaco)
                if recebidos > esperado:
                    raise ValueError('Bloco maior que o esperado.')
                arquivo.write(pedaco)
                resumo.update(pedaco)
            if recebidos != esperado:
                raise ValueError(f'Bloco incompleto: esperado {esperado} bytes, recebido {recebidos}.')
            arquivo.flush()
        return resumo.hexdigest()

    def ler(self, nome, deslocamento, tamanho):
        with self.caminho(nome).open('rb') as arquivo:
            arquivo.seek(deslocamento)
            dados = arquivo.read(tamanho)
        if len(dados) != tamanho:
            raise ValueError('Bloco temporário incompleto.')
        return dados

    def resumo(self, nome, tamanho):
        resumo, restante = hashlib.sha256(), tamanho
        with self.caminho(nome).open('rb') as arquivo:
            while restante:
                pedaco = arquivo.read(min(LEITURA, restante))
                if not pedaco:
                    raise ValueError('Arquivo temporário menor que o esperado.')
                resumo.update(pedaco)
                restante -= len(pedaco)
        return resumo.hexdigest()

    @staticmethod
    def resumir_fluxo(fluxo, esperado):
        """Calcula o SHA-256 de um bloco reenviado sem gravá-lo (reenvio idempotente)."""
        resumo, recebidos = hashlib.sha256(), 0
        while True:
            pedaco = fluxo.read(min(LEITURA, esperado + 1 - recebidos))
            if not pedaco:
                break
            recebidos += len(pedaco)
            if recebidos > esperado:
                raise ValueError('Bloco maior que o esperado.')
            resumo.update(pedaco)
        if recebidos != esperado:
            raise ValueError(f'Bloco incompleto: esperado {esperado} bytes, recebido {recebidos}.')
        return resumo.hexdigest()

    def verificar(self, nome, tamanho, chunk, resumos_blocos):
        """Uma única leitura: confere o SHA-256 de cada bloco registrado e devolve o SHA-256 total."""
        total = hashlib.sha256()
        with self.caminho(nome).open('rb') as arquivo:
            for indice, esperado in enumerate(resumos_blocos):
                restante = min(chunk, tamanho - indice * chunk)
                bloco = hashlib.sha256()
                while restante:
                    pedaco = arquivo.read(min(LEITURA, restante))
                    if not pedaco:
                        raise ValueError('Arquivo temporário menor que o esperado.')
                    bloco.update(pedaco)
                    total.update(pedaco)
                    restante -= len(pedaco)
                if bloco.hexdigest() != esperado:
                    raise ValueError('Bloco temporário corrompido.')
        return total.hexdigest()

    def tamanho_real(self, nome):
        return self.caminho(nome).stat().st_size

    def remover(self, nome):
        try:
            self.caminho(nome).unlink(missing_ok=True)
        except (OSError, ValueError):
            pass
        with self._trava_global:
            self._travas.pop(nome, None)

    def livre(self):
        return shutil.disk_usage(self.pasta).free

    def limpar_orfaos(self, validos):
        """Remove ``.part`` que não pertencem a nenhuma transferência registrada."""
        for arquivo in self.pasta.glob('*.part'):
            if arquivo.stem not in validos:
                try:
                    arquivo.unlink()
                except OSError:
                    pass

    def __contains__(self, nome):
        try:
            return self.caminho(nome).exists()
        except ValueError:
            return False


def garantir_fora(pasta, base_proibida):
    """Garante que a área temporária não esteja dentro de uma pasta estática/servida."""
    pasta, base = Path(pasta).resolve(), Path(base_proibida).resolve()
    if pasta.is_relative_to(base):
        raise ValueError('REMOTE_EXPLORER_TRANSFER_DIR não pode ficar dentro de uma pasta servida pelo Flask.')
    return os.fspath(pasta)
