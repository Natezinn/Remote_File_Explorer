import hashlib
import json
import os
import socket
import sys
import threading
from contextlib import contextmanager
from pathlib import Path

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import requests

from agent.arquivos import Compartilhamentos, caminhos_protegidos_padrao, mensagem_erro
from agent.config import caminho_configuracao, ler_configuracao, obter_opcoes, salvar_configuracao
from comum.protocolo import COMANDOS_TRANSFERENCIA, validar_comando

TENTATIVAS_BLOCO = 5
TIMEOUT_JSON = (5, 15)
TIMEOUT_BLOCO = (5, 120)


class TransferenciaInterrompida(ValueError):
    """O servidor recusou o bloco (cancelada, expirada ou estado incorreto)."""


@contextmanager
def bloquear_instancia(caminho):
    caminho.parent.mkdir(parents=True, exist_ok=True)
    with caminho.with_suffix('.lock').open('a+b') as arquivo:
        try:
            if os.fstat(arquivo.fileno()).st_size == 0:
                arquivo.write(b'0')
                arquivo.flush()
            arquivo.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(arquivo.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(arquivo, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as erro:
            raise ValueError('Já existe um agente usando esta configuração.') from erro
        try:
            yield
        finally:
            arquivo.seek(0)
            if os.name == 'nt':
                msvcrt.locking(arquivo.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(arquivo, fcntl.LOCK_UN)


class Agente:
    def __init__(self, caminho=None, informar=print):
        self.caminho = caminho or caminho_configuracao()
        self.dados = ler_configuracao(self.caminho)
        self.servidor, definicoes, self.certificado, self.convite = obter_opcoes(self.dados)
        if self.dados.get('agent_id') and self.dados.get('registered_server') != self.servidor:
            raise ValueError('A identidade pertence a outro servidor. Use outro arquivo de configuração.')
        # Segredos do próprio agente ficam protegidos mesmo que o disco inteiro seja compartilhado.
        protegidos = caminhos_protegidos_padrao() + [
            self.caminho, self.caminho.with_suffix('.tmp'), self.caminho.with_suffix('.lock')]
        if isinstance(self.certificado, str):
            protegidos.append(Path(self.certificado))
        self.compartilhamentos = Compartilhamentos(definicoes, protegidos)
        self.informar = informar
        self.parar = threading.Event()
        self.sessao = requests.Session()

    @property
    def explorador(self):
        """Compatibilidade: compartilhamento ``default`` (ou o primeiro configurado)."""
        return self.compartilhamentos.padrao

    # ----- HTTP ------------------------------------------------------------------------
    def cabecalhos(self):
        if self.dados.get('token'):
            return {'Authorization': f"Bearer {self.dados['token']}"}
        return {}

    def requisitar(self, metodo, caminho, dados=None):
        resposta = self.sessao.request(metodo, self.servidor + caminho, json=dados, headers=self.cabecalhos(),
                                       timeout=TIMEOUT_JSON, verify=self.certificado, allow_redirects=False)
        if resposta.status_code in (301, 302, 303, 307, 308):
            raise ValueError('Configure o endereço final do servidor, sem redirecionamentos.')
        resposta.raise_for_status()
        return resposta.json()

    def requisitar_bloco(self, metodo, caminho, corpo=None, extras=None):
        """Requisição binária repetível, com timeout próprio e backoff limitado."""
        for tentativa in range(TENTATIVAS_BLOCO):
            try:
                resposta = self.sessao.request(
                    metodo, self.servidor + caminho, data=corpo, timeout=TIMEOUT_BLOCO, verify=self.certificado,
                    allow_redirects=False, headers={**self.cabecalhos(), **(extras or {}),
                                                    'Content-Type': 'application/octet-stream'})
                if resposta.status_code in (404, 409, 410, 413):
                    try:
                        mensagem = resposta.json().get('message')
                    except ValueError:
                        mensagem = None
                    raise TransferenciaInterrompida(mensagem or 'A transferência foi cancelada ou expirou no servidor.')
                if resposta.status_code == 429 or resposta.status_code >= 500:
                    raise requests.HTTPError(f'Servidor respondeu {resposta.status_code}.', response=resposta)
                resposta.raise_for_status()
                return resposta
            except (requests.ConnectionError, requests.Timeout, requests.HTTPError) as erro:
                repetivel = not isinstance(erro, requests.HTTPError) or erro.response.status_code in (429, 500, 502, 503, 504)
                if not repetivel or tentativa == TENTATIVAS_BLOCO - 1:
                    raise
                self.parar.wait(min(2 ** tentativa, 10))

    def baixar_bloco(self, transferencia, indice):
        resposta = self.requisitar_bloco('GET', f'/api/agent/transfers/{transferencia}/chunks/{indice}')
        esperado = resposta.headers.get('X-Chunk-SHA256')
        if esperado:
            if hashlib.sha256(resposta.content).hexdigest() != esperado:
                raise ValueError('Bloco corrompido no caminho entre servidor e agente.')
        return resposta.content

    def enviar_bloco(self, transferencia, indice, dados, resumo):
        self.requisitar_bloco('PUT', f'/api/agent/transfers/{transferencia}/chunks/{indice}', dados,
                              {'X-Chunk-SHA256': resumo})

    # ----- ciclo de vida ---------------------------------------------------------------
    def registrar(self):
        resposta = self.requisitar('POST', '/api/agents/register', {
            'name': socket.gethostname(), 'agent_id': self.dados.get('agent_id'),
            'enrollment_token': self.convite, 'shares': self.compartilhamentos.resumo(),
        })
        self.dados['agent_id'] = resposta['agent_id']
        if resposta.get('token'):
            self.dados['token'] = resposta['token']
        self.dados['registered_server'] = self.servidor
        self.dados.pop('enrollment_token', None)
        salvar_configuracao(self.caminho, self.dados)

    def enviar_heartbeat(self):
        while not self.parar.is_set():
            try:
                self.requisitar('POST', f"/api/agents/{self.dados['agent_id']}/heartbeat",
                                {'shares': self.compartilhamentos.resumo()})
            except (requests.RequestException, ValueError):
                pass
            self.parar.wait(5)

    def registrar_parcial(self, caminho):
        self.dados['pending']['part'] = str(caminho)
        salvar_configuracao(self.caminho, self.dados)

    def enviar_pendente(self):
        pendente = self.dados.get('pending')
        if not pendente:
            return
        if pendente.get('response') is None:
            parcial = pendente.get('part')
            if parcial and Path(parcial).name.endswith('.part'):
                Path(parcial).unlink(missing_ok=True)
            pendente['response'] = {'status': 'error', 'result': {
                'message': 'O agente foi interrompido. Verifique a pasta: a operação pode ter sido parcialmente executada.'}}
            salvar_configuracao(self.caminho, self.dados)
        try:
            resposta = self.requisitar('POST', f"/api/commands/{pendente['id']}/result", pendente['response'])
            if not resposta.get('accepted', True):
                self.informar('Resultado já finalizado no servidor. Confira a pasta antes de repetir a operação.')
        except requests.HTTPError as erro:
            if erro.response.status_code != 404:
                raise
            self.informar('Comando expirou e foi removido do servidor. O resultado local será descartado.')
        self.dados.pop('pending', None)
        salvar_configuracao(self.caminho, self.dados)

    def executar_transferencia(self, comando):
        tipo, relativo, parametros = validar_comando(comando, transferencia=True)
        explorador = self.compartilhamentos.obter(parametros['share_id'])
        transferencia = parametros['transfer_id']
        if tipo == 'upload':
            return explorador.receber_upload(
                relativo, transferencia, parametros['size'], parametros['sha256'], parametros['chunk_size'],
                lambda indice: self.baixar_bloco(transferencia, indice), self.registrar_parcial)
        return explorador.enviar_download(
            relativo, parametros['chunk_size'], parametros['max_size'],
            lambda tamanho: self.requisitar('POST', f'/api/agent/transfers/{transferencia}/begin', {'size': tamanho}),
            lambda indice, dados, resumo: self.enviar_bloco(transferencia, indice, dados, resumo))

    def executar_ciclo(self):
        self.enviar_pendente()
        comando = self.requisitar('GET', f"/api/agents/{self.dados['agent_id']}/commands/next")
        if comando.get('command') is None:
            return
        # Somente metadados pequenos são persistidos: nunca bytes do arquivo.
        self.dados['pending'] = {'id': comando['id'], 'response': None}
        if comando.get('transfer_id'):
            self.dados['pending']['transfer_id'] = comando['transfer_id']
        salvar_configuracao(self.caminho, self.dados)
        try:
            if comando['command'] in COMANDOS_TRANSFERENCIA:
                resultado = self.executar_transferencia(comando)
            else:
                resultado = self.compartilhamentos.executar(comando)
            resposta = {'status': 'done', 'result': resultado}
        except requests.HTTPError as erro:
            try:
                mensagem = erro.response.json().get('message')
            except (ValueError, AttributeError):
                mensagem = None
            resposta = {'status': 'error', 'result': {'message': mensagem or
                        f'Falha de comunicação com o servidor durante a transferência ({erro.response.status_code}).'}}
        except requests.RequestException:
            resposta = {'status': 'error', 'result': {
                'message': 'Conexão com o servidor perdida durante a transferência. Tente novamente.'}}
        except (OSError, ValueError) as erro:
            resposta = {'status': 'error', 'result': {'message': mensagem_erro(erro)}}
        self.dados['pending']['response'] = resposta
        self.dados['pending'].pop('part', None)
        salvar_configuracao(self.caminho, self.dados)
        self.enviar_pendente()
        self.informar(f"{comando['command']}: {resposta['status']} — {comando.get('share_id', 'default')}:{comando['path']}")

    def executar(self):
        with bloquear_instancia(self.caminho):
            for linha in self.compartilhamentos.descrever_local():
                self.informar(f'Compartilhamento autorizado: {linha}')
            self.compartilhamentos.criar_demonstracao()
            registrado = False
            pulsacao = None
            try:
                while not self.parar.is_set():
                    try:
                        if not registrado:
                            self.registrar()
                            registrado = True
                            pulsacao = threading.Thread(target=self.enviar_heartbeat, daemon=True)
                            pulsacao.start()
                            self.informar('Agente conectado. Aguardando operações autorizadas.')
                        self.executar_ciclo()
                    except requests.HTTPError as erro:
                        if erro.response.status_code in (401, 403):
                            self.informar('Autorização recusada. Verifique o código de cadastro ou a revogação do agente.')
                        else:
                            self.informar(f'Servidor retornou erro {erro.response.status_code}. Tentando novamente...')
                        self.parar.wait(5)
                    except (requests.RequestException, json.JSONDecodeError):
                        self.informar('Servidor indisponível. Tentando novamente...')
                        self.parar.wait(5)
                    self.parar.wait(2)
            finally:
                self.parar.set()
                if pulsacao:
                    pulsacao.join(timeout=21)


if __name__ == '__main__':
    for fluxo in (sys.stdout, sys.stderr):
        if hasattr(fluxo, 'reconfigure'):
            fluxo.reconfigure(errors='replace')  # consoles cp850/cp1252 não derrubam o agente
    try:
        Agente().executar()
    except KeyboardInterrupt:
        print('\nAgente encerrado.')
    except (ValueError, OSError) as erro:
        raise SystemExit(str(erro))
