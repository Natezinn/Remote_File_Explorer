import gc
import hashlib
import json
import os
import tempfile
import threading
import time
import tracemalloc
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import requests
from werkzeug.serving import make_server

from agent.agent import Agente, bloquear_instancia
from agent.arquivos import AcessoNegado, Compartilhamentos, Explorador, caminhos_protegidos_padrao
from comum.protocolo import MIB, normalizar_caminho, total_chunks, validar_comando
from server.app import criar_aplicacao
from server.database import conectar

COMPARTILHAMENTOS_SERVIDOR = [{'id': 'default', 'label': 'Pasta compartilhada', 'mode': 'read_write'},
                              {'id': 'leitura', 'label': 'Somente leitura', 'mode': 'read'}]
TESTES_GRANDES = os.getenv('REMOTE_EXPLORER_TESTES_GRANDES') == '1'


def sha(dados):
    return hashlib.sha256(dados).hexdigest()


def conteudo_binario(tamanho, semente=7):
    """Bytes pseudoaleatórios (todos os 256 valores), sem depender de arquivos externos."""
    bloco = hashlib.sha256(str(semente).encode()).digest() * 2048 + bytes(range(256))
    repeticoes = tamanho // len(bloco) + 1
    return (bloco * repeticoes)[:tamanho]


class BaseProjeto(unittest.TestCase):
    def setUp(self):
        self.temporario = tempfile.TemporaryDirectory()
        self.pasta = Path(self.temporario.name)
        self.banco = self.pasta / 'teste.db'
        self.aplicacao = criar_aplicacao({'TESTING': True, 'DATABASE': str(self.banco), 'SECRET_KEY': 'chave-apenas-para-testes',
                                          'TRANSFER_DIR': str(self.pasta / 'transferencias'), 'TRANSFER_MIN_FREE': 0})
        self.armazenamento = self.aplicacao.extensions['transferencias']
        with conectar(self.banco) as conexao:
            conexao.execute('INSERT INTO users(name,password_hash,role,created_at) VALUES(?,?,?,?)',
                            ('administrador', 'sem-senha', 'admin', time.time()))
        self.cliente = self.aplicacao.test_client()
        self.csrf = self.entrar(self.cliente, 'administrador')
        resposta = self.postar('/api/enrollments', {}).json
        self.convite = resposta['token']
        resposta = self.cliente.post('/api/agents/register', json={'name': 'PC de teste', 'enrollment_token': self.convite,
                                                                   'shares': COMPARTILHAMENTOS_SERVIDOR})
        self.assertEqual(resposta.status_code, 201)
        self.identificador = resposta.json['agent_id']
        self.token = resposta.json['token']
        self.cabecalhos = {'Authorization': f'Bearer {self.token}'}
        (self.pasta / 'somente_leitura').mkdir()
        (self.pasta / 'somente_leitura' / 'leia.txt').write_text('conteúdo protegido contra escrita', encoding='utf-8')
        self.compartilhamentos = Compartilhamentos([
            {'id': 'default', 'label': 'Pasta compartilhada', 'path': str(self.pasta / 'compartilhada'),
             'mode': 'read_write', 'demo': True},
            {'id': 'leitura', 'label': 'Somente leitura', 'path': str(self.pasta / 'somente_leitura'), 'mode': 'read'},
        ])
        self.compartilhamentos.criar_demonstracao()
        self.explorador = self.compartilhamentos.obter('default')

    def tearDown(self):
        self.temporario.cleanup()

    # ----- utilidades ----------------------------------------------------------------
    def entrar(self, cliente, nome):
        csrf = cliente.get('/api/session').json['csrf']
        resposta = cliente.post('/api/login', json={'name': nome}, headers={'X-CSRF-Token': csrf})
        self.assertEqual(resposta.status_code, 200)
        return resposta.json['csrf']

    def postar(self, rota, dados):
        return self.cliente.post(rota, json=dados, headers={'X-CSRF-Token': self.csrf})

    def criar_comando(self, comando, caminho='.', **parametros):
        resposta = self.postar(f'/api/agents/{self.identificador}/commands', {'command': comando, 'path': caminho, **parametros})
        self.assertEqual(resposta.status_code, 201, resposta.json)
        return resposta.json['command_id']

    def entregar(self):
        return self.cliente.get(f'/api/agents/{self.identificador}/commands/next', headers=self.cabecalhos).json

    def executar_como_agente(self, comando):
        """Simula o agente real usando o cliente de testes do Flask para os blocos."""
        if comando['command'] not in {'upload', 'download'}:
            return self.compartilhamentos.executar(comando)
        _, relativo, parametros = validar_comando(comando, transferencia=True)
        explorador = self.compartilhamentos.obter(parametros['share_id'])
        transferencia = parametros['transfer_id']

        def verificar(resposta):
            if resposta.status_code != 200:
                raise ValueError(resposta.json['message'])
            return resposta

        if comando['command'] == 'upload':
            def obter(indice):
                resposta = verificar(self.cliente.get(f'/api/agent/transfers/{transferencia}/chunks/{indice}', headers=self.cabecalhos))
                self.assertEqual(sha(resposta.data), resposta.headers['X-Chunk-SHA256'])
                return resposta.data
            return explorador.receber_upload(relativo, transferencia, parametros['size'], parametros['sha256'],
                                             parametros['chunk_size'], obter)
        return explorador.enviar_download(
            relativo, parametros['chunk_size'], parametros['max_size'],
            lambda tamanho: verificar(self.cliente.post(f'/api/agent/transfers/{transferencia}/begin', json={'size': tamanho},
                                                         headers=self.cabecalhos)),
            lambda indice, dados, resumo: verificar(self.cliente.put(
                f'/api/agent/transfers/{transferencia}/chunks/{indice}', data=dados,
                headers={**self.cabecalhos, 'X-Chunk-SHA256': resumo, 'Content-Type': 'application/octet-stream'})))

    def concluir(self, codigo=None):
        comando = self.entregar()
        if codigo:
            self.assertEqual(comando['id'], codigo)
        try:
            resultado = {'status': 'done', 'result': self.executar_como_agente(comando)}
        except (OSError, ValueError) as erro:
            resultado = {'status': 'error', 'result': {'message': str(erro)}}
        resposta = self.cliente.post(f"/api/commands/{comando['id']}/result", json=resultado, headers=self.cabecalhos)
        self.assertEqual(resposta.status_code, 200)
        return self.cliente.get(f"/api/commands/{comando['id']}").json

    def operar(self, comando, caminho='.', **parametros):
        codigo = self.criar_comando(comando, caminho, **parametros)
        resultado = self.concluir(codigo)
        self.assertEqual(resultado['status'], 'done', resultado)
        return resultado

    def criar_upload(self, caminho, conteudo, share='default', informar_hash=True, cliente=None, csrf=None):
        cliente, csrf = cliente or self.cliente, csrf or self.csrf
        dados = {'direction': 'upload', 'share_id': share, 'path': caminho, 'size': len(conteudo)}
        if informar_hash:
            dados['sha256'] = sha(conteudo)
        return cliente.post(f'/api/agents/{self.identificador}/transfers', json=dados, headers={'X-CSRF-Token': csrf})

    def enviar_bloco(self, transferencia, indice, dados, **cabecalhos):
        return self.cliente.put(f'/api/transfers/{transferencia}/chunks/{indice}', data=dados,
                                headers={'X-CSRF-Token': self.csrf, 'Content-Type': 'application/octet-stream', **cabecalhos})

    def enviar_arquivo(self, caminho, conteudo, share='default'):
        resposta = self.criar_upload(caminho, conteudo, share)
        self.assertEqual(resposta.status_code, 201, resposta.json)
        transferencia, bloco = resposta.json['transfer_id'], resposta.json['chunk_size']
        for indice in range(total_chunks(len(conteudo), bloco)):
            resposta = self.enviar_bloco(transferencia, indice, conteudo[indice * bloco:(indice + 1) * bloco])
            self.assertEqual(resposta.status_code, 200, resposta.json)
        resposta = self.postar(f'/api/transfers/{transferencia}/finalize', {})
        self.assertEqual(resposta.status_code, 200, resposta.json)
        self.assertEqual(resposta.json['status'], 'ready')
        resultado = self.concluir()
        return transferencia, resultado

    def baixar_arquivo(self, caminho, share='default'):
        resposta = self.postar(f'/api/agents/{self.identificador}/transfers', {'direction': 'download', 'share_id': share, 'path': caminho})
        self.assertEqual(resposta.status_code, 201, resposta.json)
        transferencia = resposta.json['transfer_id']
        resultado = self.concluir()
        estado = self.cliente.get(f'/api/transfers/{transferencia}').json
        return transferencia, resultado, estado

    def ida_e_volta(self, tamanho, nome='arquivo.bin'):
        conteudo = conteudo_binario(tamanho, tamanho)
        _, resultado = self.enviar_arquivo(nome, conteudo)
        self.assertEqual(resultado['status'], 'done', resultado)
        self.assertEqual(sha((self.explorador.raiz / nome).read_bytes()), sha(conteudo))
        transferencia, resultado, estado = self.baixar_arquivo(nome)
        self.assertEqual(resultado['status'], 'done', resultado)
        self.assertEqual(estado['status'], 'done')
        self.assertEqual(estado['sha256'], sha(conteudo))
        resposta = self.cliente.get(f'/api/transfers/{transferencia}/download')
        self.assertEqual(resposta.status_code, 200)
        self.assertIn('attachment', resposta.headers['Content-Disposition'])
        self.assertEqual(sha(resposta.get_data()), sha(conteudo))
        resposta.close()
        return conteudo


class TestesProjeto(BaseProjeto):
    """Testes originais, adaptados ao novo protocolo (nenhum foi removido)."""

    def test_ciclo_completo_das_operacoes(self):
        itens = self.operar('list_dir')['result']['items']
        self.assertEqual([item['type'] for item in itens], ['folder', 'file'])
        self.operar('mkdir', 'documentos/faculdade')
        conteudo = bytes(range(256)) + 'ação\n'.encode()
        _, resultado = self.enviar_arquivo('documentos/faculdade/ação.bin', conteudo)
        self.assertEqual(resultado['status'], 'done', resultado)
        transferencia, resultado, _ = self.baixar_arquivo('documentos/faculdade/ação.bin')
        self.assertNotIn('content', resultado['result'])
        resposta = self.cliente.get(f'/api/transfers/{transferencia}/download')
        self.assertEqual(resposta.data, conteudo)
        self.assertIn('attachment', resposta.headers['Content-Disposition'])
        resposta.close()
        self.operar('rename', 'documentos/faculdade/ação.bin', destination='documentos/faculdade/novo.bin')
        self.operar('copy', 'documentos/faculdade', destination='copia')
        self.operar('move', 'copia/novo.bin', destination='movido.bin')
        encontrados = self.operar('search', query='MOVIDO')['result']['items']
        self.assertEqual(encontrados[0]['path'], 'movido.bin')
        self.operar('delete', 'movido.bin', confirmed=True)
        self.operar('delete', 'copia', confirmed=True)
        self.assertFalse((self.explorador.raiz / 'copia').exists())
        self.assertTrue((self.explorador.raiz / 'documentos/faculdade/novo.bin').exists())

    def test_upload_nao_sobrescreve(self):
        _, resultado = self.enviar_arquivo('exemplo.txt', b'novo')
        self.assertEqual(resultado['status'], 'error')
        self.assertIn('demonstração', (self.explorador.raiz / 'exemplo.txt').read_text(encoding='utf-8'))
        self.assertEqual(list(self.explorador.raiz.glob('.*.part')), [])

    def test_arquivo_vazio_e_limite(self):
        _, resultado = self.enviar_arquivo('vazio.txt', b'')
        self.assertEqual(resultado['status'], 'done', resultado)
        self.assertEqual((self.explorador.raiz / 'vazio.txt').stat().st_size, 0)
        self.aplicacao.config['MAX_TRANSFER_SIZE'] = 2 * MIB
        resposta = self.postar(f'/api/agents/{self.identificador}/transfers',
                               {'direction': 'upload', 'share_id': 'default', 'path': 'grande', 'size': 2 * MIB + 1})
        self.assertEqual(resposta.status_code, 413)
        with (self.explorador.raiz / 'grande').open('wb') as arquivo:
            arquivo.truncate(2 * MIB + 1)
        _, resultado, estado = self.baixar_arquivo('grande')
        self.assertEqual(resultado['status'], 'error')
        self.assertEqual(estado['status'], 'error')

    def test_traversal_e_nomes_windows(self):
        for caminho in ['../fora', '../../Windows/System32', '/etc', 'C:\\Windows', '\\\\servidor\\pasta', 'a/../b',
                        'arquivo:stream', 'NUL.txt', 'pasta./x', 'x\x00', '\\\\SERVIDOR\\C$', 'C:', 'COM1', 'lpt9.log']:
            with self.subTest(caminho=caminho):
                with self.assertRaises(ValueError):
                    normalizar_caminho(caminho)
                resposta = self.postar(f'/api/agents/{self.identificador}/commands', {'command': 'list_dir', 'path': caminho})
                self.assertEqual(resposta.status_code, 400)
                resposta = self.postar(f'/api/agents/{self.identificador}/transfers',
                                       {'direction': 'download', 'share_id': 'default', 'path': caminho})
                self.assertEqual(resposta.status_code, 400)

    def test_raiz_confirmacao_e_destino_interno(self):
        for dados in [{'command': 'delete', 'path': '.', 'confirmed': True}, {'command': 'delete', 'path': 'documentos'},
                      {'command': 'execute', 'path': 'exemplo.txt'}]:
            resposta = self.postar(f'/api/agents/{self.identificador}/commands', dados)
            self.assertEqual(resposta.status_code, 400)
        codigo = self.criar_comando('copy', 'documentos', destination='documentos/interna')
        self.assertEqual(self.concluir(codigo)['status'], 'error')

    def test_hard_link_bloqueado(self):
        externo = self.pasta / 'segredo.txt'
        externo.write_text('segredo', encoding='utf-8')
        os.link(externo, self.explorador.raiz / 'atalho.txt')
        with self.assertRaises(PermissionError):
            self.explorador.caminho_seguro('atalho.txt')
        listagem = self.explorador.listar(self.explorador.raiz)
        self.assertEqual(listagem['skipped'], 1)
        bloqueado = next(item for item in listagem['items'] if item['name'] == 'atalho.txt')
        self.assertEqual(bloqueado['type'], 'blocked')

    def test_symlink_bloqueado(self):
        destino = self.pasta / 'externa'
        destino.mkdir()
        try:
            (self.explorador.raiz / 'atalho').symlink_to(destino, target_is_directory=True)
        except OSError:
            self.skipTest('O Windows não concedeu permissão para criar symlink.')
        with self.assertRaises(PermissionError):
            self.explorador.caminho_seguro('atalho')

    def test_autenticacao_e_csrf(self):
        anonimo = self.aplicacao.test_client()
        self.assertEqual(anonimo.get('/api/agents').status_code, 401)
        self.assertEqual(self.cliente.post('/api/enrollments', json={}).status_code, 403)
        self.assertEqual(anonimo.post('/api/agents/register', json={'name': 'invasor'}).status_code, 401)
        self.assertEqual(self.cliente.get(f'/api/agents/{self.identificador}/commands/next').status_code, 401)
        self.assertEqual(self.cliente.get('/').status_code, 200)
        self.assertIn("default-src 'self'", self.cliente.get('/').headers['Content-Security-Policy'])
        resposta = self.cliente.post(f'/api/agents/{self.identificador}/transfers',
                                     json={'direction': 'download', 'share_id': 'default', 'path': 'exemplo.txt'})
        self.assertEqual(resposta.status_code, 403)

    def test_convite_uso_unico_e_identidade(self):
        resposta = self.cliente.post('/api/agents/register', json={'name': 'outro', 'enrollment_token': self.convite})
        self.assertEqual(resposta.status_code, 401)
        resposta = self.cliente.post('/api/agents/register', json={'name': 'renomeado', 'agent_id': self.identificador}, headers=self.cabecalhos)
        self.assertEqual(resposta.json['agent_id'], self.identificador)
        self.assertNotIn('token', resposta.json)

    def test_permissoes_leitura_edicao_e_revogacao(self):
        self.assertEqual(self.postar('/api/users', {'name': 'leitor'}).status_code, 201)
        leitor = self.aplicacao.test_client()
        csrf = self.entrar(leitor, 'leitor')
        cabecalhos = {'X-CSRF-Token': csrf}
        self.assertEqual(leitor.get('/api/agents').json, [])
        usuarios = self.cliente.get('/api/users').json
        codigo_usuario = next(usuario['id'] for usuario in usuarios if usuario['name'] == 'leitor')
        for nivel, esperado in [('read', 403), ('write', 201), ('none', 403)]:
            resposta = self.cliente.put(f'/api/agents/{self.identificador}/permissions', json={'user_id': codigo_usuario, 'level': nivel}, headers={'X-CSRF-Token': self.csrf})
            self.assertEqual(resposta.status_code, 200)
            resposta = leitor.post(f'/api/agents/{self.identificador}/commands', json={'command': 'mkdir', 'path': 'permitida'}, headers=cabecalhos)
            self.assertEqual(resposta.status_code, esperado)
            resposta = self.criar_upload('permitido.bin', b'abc', cliente=leitor, csrf=csrf)
            self.assertEqual(resposta.status_code, esperado)
        self.assertEqual(leitor.get('/api/audit').status_code, 403)

    def test_revogacao_do_agente(self):
        codigo = self.criar_comando('list_dir')
        transferencia = self.criar_upload('x.bin', b'abc').json['transfer_id']
        self.assertEqual(self.postar(f'/api/agents/{self.identificador}/revoke', {}).status_code, 200)
        self.assertEqual(self.cliente.post(f'/api/agents/{self.identificador}/heartbeat', json={}, headers=self.cabecalhos).status_code, 401)
        self.assertEqual(self.cliente.get('/api/agents').json, [])
        with conectar(self.banco) as conexao:
            self.assertEqual(conexao.execute('SELECT status FROM commands WHERE id = ?', (codigo,)).fetchone()[0], 'error')
            self.assertEqual(conexao.execute('SELECT status FROM transfers WHERE id = ?', (transferencia,)).fetchone()[0], 'error')

    def test_resultado_nao_pode_ser_forjado_ou_sobrescrito(self):
        codigo = self.criar_comando('list_dir')
        dados = {'status': 'done', 'result': {}}
        self.assertEqual(self.cliente.post(f'/api/commands/{codigo}/result', json=dados).status_code, 401)
        self.assertEqual(self.cliente.post(f'/api/commands/{codigo}/result', json=dados, headers=self.cabecalhos).status_code, 409)
        resultado = self.concluir(codigo)
        resposta = self.cliente.post(f'/api/commands/{codigo}/result', json=dados, headers=self.cabecalhos)
        self.assertFalse(resposta.json['accepted'])
        self.assertEqual(self.cliente.get(f'/api/commands/{codigo}').json, resultado)

    def test_claim_atomico_com_dois_consumidores(self):
        codigo = self.criar_comando('list_dir')
        def consultar(_):
            with self.aplicacao.test_client() as cliente:
                return cliente.get(f'/api/agents/{self.identificador}/commands/next', headers=self.cabecalhos).json
        with ThreadPoolExecutor(max_workers=2) as executor:
            respostas = list(executor.map(consultar, range(2)))
        self.assertEqual(sum(resposta.get('id') == codigo for resposta in respostas), 1)
        self.assertEqual(sum(resposta.get('command') is None for resposta in respostas), 1)

    def test_expiracao_sem_reexecucao(self):
        codigo = self.criar_comando('list_dir')
        self.entregar()
        with conectar(self.banco) as conexao:
            conexao.execute('UPDATE commands SET started_at = ?, updated_at = NULL WHERE id = ?', (time.time() - 301, codigo))
        self.assertEqual(self.cliente.get(f'/api/commands/{codigo}').json['status'], 'error')
        self.assertIsNone(self.entregar()['command'])

    def test_offline_e_auditoria(self):
        with conectar(self.banco) as conexao:
            conexao.execute('UPDATE agents SET last_seen = ?', (time.time() - 16,))
        self.assertFalse(self.cliente.get('/api/agents').json[0]['online'])
        self.assertEqual(self.postar(f'/api/agents/{self.identificador}/commands', {'command': 'list_dir'}).status_code, 409)
        self.assertEqual(self.criar_upload('offline.bin', b'1').status_code, 409)
        self.assertEqual(self.cliente.post(f'/api/agents/{self.identificador}/heartbeat', headers=self.cabecalhos, json={}).status_code, 200)
        self.assertTrue(self.cliente.get('/api/agents').json[0]['online'])
        eventos = self.cliente.get('/api/audit').json
        self.assertTrue(any(evento['action'] == 'registrar_agente' for evento in eventos))
        self.assertNotIn(self.token, json.dumps(eventos))

    def test_agente_http_real_reenvia_resultado_sem_repetir_operacao(self):
        servidor = make_server('127.0.0.1', 0, self.aplicacao, threaded=True)
        tarefa = threading.Thread(target=servidor.serve_forever, daemon=True)
        tarefa.start()
        configuracao = self.pasta / 'config' / 'agent_config.json'
        convite = self.postar('/api/enrollments', {}).json['token']
        ambiente = {'REMOTE_EXPLORER_SERVER': f'http://127.0.0.1:{servidor.server_port}',
                    'REMOTE_EXPLORER_ROOT': str(self.pasta / 'raiz_http'), 'REMOTE_EXPLORER_ENROLLMENT': convite}
        try:
            with patch.dict(os.environ, ambiente):
                agente = Agente(configuracao, informar=lambda mensagem: None)
                agente.registrar()
                self.identificador = agente.dados['agent_id']
                codigo = self.criar_comando('mkdir', 'nova')
                requisitar_original = agente.requisitar
                def interromper(metodo, caminho, dados=None):
                    if caminho.endswith('/result'):
                        raise requests.ConnectionError('Queda simulada depois de executar.')
                    return requisitar_original(metodo, caminho, dados)
                with patch.object(agente, 'requisitar', side_effect=interromper):
                    with self.assertRaises(requests.ConnectionError):
                        agente.executar_ciclo()
                self.assertTrue((agente.explorador.raiz / 'nova').is_dir())
                reiniciado = Agente(configuracao, informar=lambda mensagem: None)
                reiniciado.registrar()
                with patch.object(reiniciado.compartilhamentos, 'executar', side_effect=AssertionError('Não pode repetir')):
                    reiniciado.executar_ciclo()
                self.assertEqual(self.cliente.get(f'/api/commands/{codigo}').json['status'], 'done')
                self.assertNotIn('pending', json.loads(configuracao.read_text()))
        finally:
            servidor.shutdown()
            servidor.server_close()
            tarefa.join(timeout=5)

    def test_bloqueio_instancia(self):
        caminho = self.pasta / 'config.json'
        with bloquear_instancia(caminho):
            with self.assertRaises(ValueError):
                with bloquear_instancia(caminho):
                    pass

    def test_json_invalido_e_limite_login(self):
        for dados in [{'command': []}, {'command': 'list_dir', 'path': {}}, [],
                      {'command': 'upload', 'path': 'x', 'content': 'YWJj'}, {'command': 'download', 'path': 'exemplo.txt'}]:
            self.assertEqual(self.postar(f'/api/agents/{self.identificador}/commands', dados).status_code, 400)
        anonimo = self.aplicacao.test_client()
        csrf = anonimo.get('/api/session').json['csrf']
        for _ in range(4):
            self.assertEqual(anonimo.post('/api/login', json={'name': 'inexistente'}, headers={'X-CSRF-Token': csrf}).status_code, 401)
        self.assertEqual(anonimo.post('/api/login', json={'name': 'inexistente'}, headers={'X-CSRF-Token': csrf}).status_code, 429)

    def test_comando_pendente_perde_permissao(self):
        self.postar('/api/users', {'name': 'operador'})
        with conectar(self.banco) as conexao:
            codigo_usuario = conexao.execute("SELECT id FROM users WHERE name = 'operador'").fetchone()[0]
            conexao.execute('INSERT INTO permissions VALUES(?,?,1)', (codigo_usuario, self.identificador))
        cliente = self.aplicacao.test_client()
        csrf = self.entrar(cliente, 'operador')
        resposta = cliente.post(f'/api/agents/{self.identificador}/commands', json={'command': 'mkdir', 'path': 'nao_criar'}, headers={'X-CSRF-Token': csrf})
        self.assertEqual(resposta.status_code, 201)
        codigo = resposta.json['command_id']
        self.cliente.put(f'/api/agents/{self.identificador}/permissions', json={'user_id': codigo_usuario, 'level': 'read'}, headers={'X-CSRF-Token': self.csrf})
        self.assertIsNone(self.entregar()['command'])
        self.assertEqual(self.cliente.get(f'/api/commands/{codigo}').json['status'], 'error')

    def test_token_de_outro_agente_nao_assina_resultado(self):
        convite = self.postar('/api/enrollments', {}).json['token']
        outro = self.cliente.post('/api/agents/register', json={'name': 'outro', 'enrollment_token': convite}).json
        codigo = self.criar_comando('list_dir')
        self.entregar()
        resposta = self.cliente.post(f'/api/commands/{codigo}/result', json={'status': 'done', 'result': {}}, headers={'Authorization': f"Bearer {outro['token']}"})
        self.assertEqual(resposta.status_code, 401)

    def test_resultado_atrasado_e_convite_expirado(self):
        convite = self.postar('/api/enrollments', {}).json['token']
        with conectar(self.banco) as conexao:
            conexao.execute('UPDATE enrollments SET expires_at = ?', (time.time() - 1,))
        self.assertEqual(self.cliente.post('/api/agents/register', json={'name': 'atrasado', 'enrollment_token': convite}).status_code, 401)
        codigo = self.criar_comando('list_dir')
        self.entregar()
        with conectar(self.banco) as conexao:
            conexao.execute('UPDATE commands SET started_at = ?, updated_at = NULL WHERE id = ?', (time.time() - 301, codigo))
        resposta = self.cliente.post(f'/api/commands/{codigo}/result', json={'status': 'done', 'result': {}}, headers=self.cabecalhos)
        self.assertFalse(resposta.json['accepted'])
        self.assertEqual(self.cliente.get(f'/api/commands/{codigo}').json['status'], 'error')


class TestesTransferencias(BaseProjeto):
    def test_tamanhos_ida_e_volta(self):
        for tamanho in (0, 1, MIB, 9 * MIB):
            with self.subTest(tamanho=tamanho):
                self.ida_e_volta(tamanho, f'arquivo_{tamanho}.bin')

    @unittest.skipUnless(TESTES_GRANDES, 'Defina REMOTE_EXPLORER_TESTES_GRANDES=1 para 64 MiB e 100 MiB.')
    def test_arquivos_grandes_64_e_100_mib(self):
        for tamanho in (64 * MIB, 100 * MIB):
            with self.subTest(tamanho=tamanho):
                self.ida_e_volta(tamanho, f'grande_{tamanho}.bin')
                (self.explorador.raiz / f'grande_{tamanho}.bin').unlink()

    def test_binarios_identicos(self):
        assinaturas = {'a.zip': b'PK\x03\x04', 'b.pdf': b'%PDF-1.7\n', 'c.jpg': b'\xff\xd8\xff\xe0', 'd.exe': b'MZ\x90\x00'}
        for nome, cabecalho in assinaturas.items():
            with self.subTest(nome=nome):
                conteudo = cabecalho + conteudo_binario(300_000, nome) + b'\x00\r\n\x1a'
                _, resultado = self.enviar_arquivo(nome, conteudo)
                self.assertEqual(resultado['status'], 'done')
                self.assertEqual((self.explorador.raiz / nome).read_bytes(), conteudo)

    def test_limite_exato(self):
        self.aplicacao.config['MAX_TRANSFER_SIZE'] = 5 * MIB
        self.ida_e_volta(5 * MIB, 'exato.bin')
        antes = sorted(self.armazenamento.pasta.glob('*.part'))  # download concluído fica retido para o navegador
        resposta = self.postar(f'/api/agents/{self.identificador}/transfers',
                               {'direction': 'upload', 'share_id': 'default', 'path': 'mais_um.bin', 'size': 5 * MIB + 1})
        self.assertEqual(resposta.status_code, 413)
        self.assertEqual(sorted(self.armazenamento.pasta.glob('*.part')), antes)  # nada alocado para o recusado

    def test_retomada_idempotencia_e_divergencias(self):
        conteudo = conteudo_binario(9 * MIB, 'retomada')
        resposta = self.criar_upload('retomado.bin', conteudo)
        transferencia, bloco = resposta.json['transfer_id'], resposta.json['chunk_size']
        partes = [conteudo[i * bloco:(i + 1) * bloco] for i in range(3)]
        self.assertEqual(self.enviar_bloco(transferencia, 0, partes[0]).status_code, 200)
        self.assertEqual(self.enviar_bloco(transferencia, 2, partes[2]).status_code, 200)
        estado = self.cliente.get(f'/api/transfers/{transferencia}').json
        self.assertEqual(estado['received'], [0, 2])
        self.assertEqual(self.postar(f'/api/transfers/{transferencia}/finalize', {}).status_code, 409)
        self.assertEqual(self.enviar_bloco(transferencia, 0, partes[0]).status_code, 200)  # reenvio idêntico
        diferente = b'X' + partes[0][1:]
        self.assertEqual(self.enviar_bloco(transferencia, 0, diferente).status_code, 409)  # reenvio divergente
        self.assertEqual(self.enviar_bloco(transferencia, 1, partes[1][:-1]).status_code, 400)  # tamanho errado
        self.assertEqual(self.enviar_bloco(transferencia, 3, b'a').status_code, 400)  # fora da faixa
        self.assertEqual(self.enviar_bloco(transferencia, 1, partes[1], **{'X-Chunk-SHA256': '0' * 64}).status_code, 400)
        self.assertEqual(self.enviar_bloco(transferencia, 1, partes[1], **{'X-Chunk-SHA256': sha(partes[1])}).status_code, 200)
        with conectar(self.banco) as conexao:
            quantidade = conexao.execute('SELECT count(*) FROM transfer_chunks WHERE transfer_id = ?', (transferencia,)).fetchone()[0]
        self.assertEqual(quantidade, 3)
        self.assertEqual(self.postar(f'/api/transfers/{transferencia}/finalize', {}).status_code, 200)
        self.assertEqual(self.concluir()['status'], 'done')
        self.assertEqual((self.explorador.raiz / 'retomado.bin').read_bytes(), conteudo)
        self.assertEqual(self.cliente.get('/api/transfers/nao-existe').status_code, 404)
        self.assertEqual(self.enviar_bloco('00000000-0000-4000-8000-000000000000', 0, b'a').status_code, 404)

    def test_hash_final_divergente_descarta(self):
        resposta = self.criar_upload('divergente.bin', b'conteudo real')
        transferencia = resposta.json['transfer_id']
        with conectar(self.banco) as conexao:
            conexao.execute('UPDATE transfers SET sha256 = ? WHERE id = ?', ('1' * 64, transferencia))
        self.assertEqual(self.enviar_bloco(transferencia, 0, b'conteudo real').status_code, 200)
        self.assertEqual(self.postar(f'/api/transfers/{transferencia}/finalize', {}).status_code, 409)
        self.assertEqual(self.cliente.get(f'/api/transfers/{transferencia}').json['status'], 'error')
        self.assertFalse((self.explorador.raiz / 'divergente.bin').exists())

    def test_cancelamento_e_expiracao_limpam_temporarios(self):
        resposta = self.criar_upload('cancelado.bin', b'abc' * 1000)
        transferencia = resposta.json['transfer_id']
        self.assertEqual(self.enviar_bloco(transferencia, 0, b'abc' * 1000).status_code, 200)
        self.assertEqual(len(list(self.armazenamento.pasta.glob('*.part'))), 1)
        self.assertEqual(self.postar(f'/api/transfers/{transferencia}/cancel', {}).json['status'], 'cancelled')
        self.assertEqual(list(self.armazenamento.pasta.glob('*.part')), [])
        self.assertEqual(self.postar(f'/api/transfers/{transferencia}/finalize', {}).status_code, 409)
        # download cancelado antes de o agente pegar o comando
        resposta = self.postar(f'/api/agents/{self.identificador}/transfers', {'direction': 'download', 'share_id': 'default', 'path': 'exemplo.txt'})
        self.postar(f"/api/transfers/{resposta.json['transfer_id']}/cancel", {})
        self.assertIsNone(self.entregar()['command'])
        # expiração por inatividade
        transferencia = self.criar_upload('parado.bin', b'xyz').json['transfer_id']
        with conectar(self.banco) as conexao:
            conexao.execute('UPDATE transfers SET updated_at = ? WHERE id = ?', (time.time() - 10_000, transferencia))
        self.assertEqual(self.cliente.get(f'/api/transfers/{transferencia}').json['status'], 'expired')
        self.assertEqual(list(self.armazenamento.pasta.glob('*.part')), [])

    def test_cancelamento_durante_processamento_no_agente(self):
        conteudo = conteudo_binario(9 * MIB, 'cancelar')
        resposta = self.criar_upload('meio.bin', conteudo)
        transferencia, bloco = resposta.json['transfer_id'], resposta.json['chunk_size']
        for indice in range(3):
            self.enviar_bloco(transferencia, indice, conteudo[indice * bloco:(indice + 1) * bloco])
        self.postar(f'/api/transfers/{transferencia}/finalize', {})
        comando = self.entregar()
        _, relativo, parametros = validar_comando(comando, transferencia=True)
        def obter(indice):
            if indice == 1:
                self.postar(f'/api/transfers/{transferencia}/cancel', {})
            resposta = self.cliente.get(f'/api/agent/transfers/{transferencia}/chunks/{indice}', headers=self.cabecalhos)
            if resposta.status_code != 200:
                raise ValueError(resposta.json['message'])
            return resposta.data
        with self.assertRaises(ValueError):
            self.explorador.receber_upload(relativo, transferencia, parametros['size'], parametros['sha256'], bloco, obter)
        self.assertFalse((self.explorador.raiz / 'meio.bin').exists())
        self.assertEqual(list(self.explorador.raiz.glob('.*.part')), [])

    def test_arquivo_alterado_durante_download(self):
        alvo = self.explorador.raiz / 'mutante.bin'
        alvo.write_bytes(b'a' * (2 * MIB))
        def enviar(indice, dados, resumo):
            with alvo.open('ab') as arquivo:
                arquivo.write(b'b')
        with self.assertRaises(ValueError):
            self.explorador.enviar_download('mutante.bin', MIB, 10 * MIB, lambda tamanho: None, enviar)

    def test_isolamento_entre_usuarios_e_agentes(self):
        conteudo = b'dados privados'
        self.enviar_arquivo('privado.txt', conteudo)
        transferencia, _, _ = self.baixar_arquivo('privado.txt')
        self.postar('/api/users', {'name': 'curioso'})
        with conectar(self.banco) as conexao:
            codigo_usuario = conexao.execute("SELECT id FROM users WHERE name = 'curioso'").fetchone()[0]
            conexao.execute('INSERT INTO permissions VALUES(?,?,1)', (codigo_usuario, self.identificador))
        curioso = self.aplicacao.test_client()
        self.entrar(curioso, 'curioso')
        self.assertEqual(curioso.get(f'/api/transfers/{transferencia}').status_code, 403)
        self.assertEqual(curioso.get(f'/api/transfers/{transferencia}/download').status_code, 403)
        convite = self.postar('/api/enrollments', {}).json['token']
        outro = self.cliente.post('/api/agents/register', json={'name': 'outro', 'enrollment_token': convite}).json
        upload = self.criar_upload('alvo.bin', b'123').json['transfer_id']
        self.enviar_bloco(upload, 0, b'123')
        self.postar(f'/api/transfers/{upload}/finalize', {})
        self.entregar()
        estranho = {'Authorization': f"Bearer {outro['token']}"}
        self.assertEqual(self.cliente.get(f'/api/agent/transfers/{upload}/chunks/0', headers=estranho).status_code, 401)
        self.assertEqual(self.cliente.get(f'/api/agent/transfers/{upload}/chunks/0').status_code, 401)

    def test_quota_e_maximo_de_transferencias(self):
        self.aplicacao.config['TRANSFER_QUOTA'] = 2 * MIB
        self.assertEqual(self.criar_upload('a.bin', b'a' * (2 * MIB)).status_code, 201)
        self.assertEqual(self.criar_upload('b.bin', b'b').status_code, 507)
        self.aplicacao.config['TRANSFER_QUOTA'] = 100 * MIB
        self.assertEqual(self.criar_upload('c.bin', b'c').status_code, 201)
        self.assertEqual(self.criar_upload('d.bin', b'd').status_code, 201)
        self.assertEqual(self.criar_upload('e.bin', b'e').status_code, 429)

    def test_memoria_limitada_em_arquivo_grande(self):
        conteudo = conteudo_binario(24 * MIB, 'memoria')
        caminho = self.explorador.raiz / 'memoria.bin'
        caminho.write_bytes(conteudo)
        del conteudo
        # O cliente de testes do Werkzeug cria ciclos de referência por requisição; o gc.collect()
        # entre blocos isola o consumo do código de transferência (o agente real usa requests).
        enviar = self.cliente.put
        def enviar_e_coletar(*argumentos, **nomeados):
            resposta = enviar(*argumentos, **nomeados)
            gc.collect()
            return resposta
        self.cliente.put = enviar_e_coletar
        tracemalloc.start()
        try:
            transferencia, resultado, _ = self.baixar_arquivo('memoria.bin')
            _, pico = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
            del self.cliente.put
        self.assertEqual(resultado['status'], 'done')
        self.assertLess(pico, 16 * MIB, f'Pico de memória {pico / MIB:.1f} MiB')
        with conectar(self.banco) as conexao:
            maior = max(len(linha[0] or '') for tabela in ('commands', 'transfers')
                        for linha in conexao.execute(f"SELECT {'result' if tabela == 'commands' else 'error'} FROM {tabela}"))
        self.assertLess(maior, 10_000)
        self.assertLess(self.banco.stat().st_size, 2 * MIB)


class TestesCompartilhamentos(BaseProjeto):
    def test_api_expoe_somente_rotulos_e_modos(self):
        agentes = self.cliente.get('/api/agents').json
        self.assertEqual(agentes[0]['shares'], COMPARTILHAMENTOS_SERVIDOR)
        self.assertEqual(self.cliente.get(f'/api/agents/{self.identificador}/shares').json, COMPARTILHAMENTOS_SERVIDOR)
        self.assertNotIn(str(self.pasta), json.dumps(agentes))
        self.assertEqual(self.compartilhamentos.resumo(), COMPARTILHAMENTOS_SERVIDOR)

    def test_modo_leitura_bloqueia_escrita_na_api_e_no_agente(self):
        listagem = self.operar('list_dir', share_id='leitura')['result']
        self.assertEqual([item['name'] for item in listagem['items']], ['leia.txt'])
        self.assertEqual(self.baixar_arquivo('leia.txt', 'leitura')[1]['status'], 'done')
        for comando, extras in [('mkdir', {}), ('delete', {'confirmed': True}), ('rename', {'destination': 'x.txt'}),
                                ('move', {'destination': 'y.txt'}), ('copy', {'destination': 'z.txt'})]:
            with self.subTest(comando=comando):
                resposta = self.postar(f'/api/agents/{self.identificador}/commands',
                                       {'command': comando, 'path': 'leia.txt', 'share_id': 'leitura', **extras})
                self.assertEqual(resposta.status_code, 403)
                with self.assertRaises(AcessoNegado):  # comando adulterado que chegasse ao agente
                    self.compartilhamentos.executar({'command': comando, 'path': 'leia.txt', 'share_id': 'leitura', **extras})
        self.assertEqual(self.criar_upload('novo.txt', b'x', share='leitura').status_code, 403)
        with self.assertRaises(AcessoNegado):
            self.compartilhamentos.obter('leitura').receber_upload('novo.txt', '0' * 8, 1, sha(b'x'), MIB, lambda i: b'x')
        self.assertEqual(sorted(p.name for p in (self.pasta / 'somente_leitura').iterdir()), ['leia.txt'])

    def test_compartilhamento_inventado(self):
        resposta = self.postar(f'/api/agents/{self.identificador}/commands', {'command': 'list_dir', 'share_id': 'disco-d'})
        self.assertEqual(resposta.status_code, 404)
        for invalido in ['C:\\', '../x', 'Disco C', '']:
            resposta = self.postar(f'/api/agents/{self.identificador}/commands', {'command': 'list_dir', 'share_id': invalido})
            self.assertEqual(resposta.status_code, 400)
        with self.assertRaises(AcessoNegado):
            self.compartilhamentos.executar({'command': 'list_dir', 'path': '.', 'share_id': 'disco-d'})

    def test_raiz_de_volume_exige_consentimento_e_leitura(self):
        unidade = Path(self.pasta.anchor)
        with self.assertRaises(ValueError):
            Explorador(unidade, 'read')
        with self.assertRaises(ValueError):
            Explorador(unidade, 'read_write', permitir_raiz_volume=True)
        with self.assertRaises(ValueError):
            Explorador('\\\\SERVIDOR\\C$', 'read')
        documentos, exemplo = unidade / 'documentos', unidade / 'exemplo.txt'
        existiam = documentos.exists(), exemplo.exists()
        compartilhamentos = Compartilhamentos([{'id': 'disco-c', 'label': 'Disco local', 'path': str(unidade),
                                                'mode': 'read', 'allow_volume_root': True, 'demo': True}])
        compartilhamentos.criar_demonstracao()
        self.assertEqual((documentos.exists(), exemplo.exists()), existiam)  # nada criado na raiz
        listagem = compartilhamentos.executar({'command': 'list_dir', 'path': '.', 'share_id': 'disco-c', 'limit': 5})
        self.assertLessEqual(len(listagem['items']), 5)
        self.assertGreater(listagem['total'], 0)
        with self.assertRaises(AcessoNegado):
            compartilhamentos.executar({'command': 'mkdir', 'path': 'nao_criar', 'share_id': 'disco-c'})

    def test_disco_inteiro_protege_credenciais(self):
        casa = self.pasta / 'casa'
        (casa / '.ssh').mkdir(parents=True)
        (casa / '.ssh' / 'id_ed25519').write_text('chave privada', encoding='utf-8')
        (casa / 'AppData' / 'Local' / 'RemoteFileExplorer').mkdir(parents=True)
        configuracao = casa / 'AppData' / 'Local' / 'RemoteFileExplorer' / 'agent_config.json'
        configuracao.write_text('{"token": "segredo"}', encoding='utf-8')
        (casa / 'Documentos').mkdir()
        (casa / 'Documentos' / 'certificado.pem').write_text('-----BEGIN PRIVATE KEY-----', encoding='utf-8')
        (casa / 'Documentos' / 'trabalho.txt').write_text('ok', encoding='utf-8')
        ambiente = {'LOCALAPPDATA': str(casa / 'AppData' / 'Local'), 'APPDATA': str(casa / 'AppData' / 'Roaming')}
        with patch('pathlib.Path.home', return_value=casa), patch.dict(os.environ, ambiente):
            compartilhamentos = Compartilhamentos(
                [{'id': 'casa', 'label': 'Pasta pessoal', 'path': str(casa), 'mode': 'read', 'allow_volume_root': True}],
                caminhos_protegidos_padrao() + [configuracao])
            explorador = compartilhamentos.obter('casa')
            self.assertTrue(explorador.ampla)
            nomes = [item['name'] for item in explorador.listar(explorador.raiz)['items']]
            self.assertNotIn('.ssh', nomes)
            for caminho in ['.ssh/id_ed25519', 'AppData/Local/RemoteFileExplorer/agent_config.json',
                            'AppData/Local/RemoteFileExplorer', 'Documentos/certificado.pem',
                            'appdata/local/remotefileexplorer/AGENT_CONFIG.JSON']:
                with self.subTest(caminho=caminho):
                    with self.assertRaises(AcessoNegado):
                        explorador.enviar_download(caminho, MIB, MIB, lambda t: None, lambda *a: None)
            documentos = [item['name'] for item in explorador.listar(explorador.raiz / 'Documentos')['items']]
            self.assertEqual(documentos, ['trabalho.txt'])
            pesquisa = explorador.pesquisar(explorador.raiz, 'id_')
            self.assertEqual(pesquisa['items'], [])
            with self.assertRaises(ValueError):  # compartilhar a própria pasta de credenciais é recusado
                Explorador(casa / '.ssh', 'read', protegidos=caminhos_protegidos_padrao())

    def test_agente_protege_o_proprio_arquivo_de_configuracao(self):
        pasta = self.pasta / 'raiz_com_config'
        configuracao = pasta / 'agent_config.json'
        pasta.mkdir()
        configuracao.write_text(json.dumps({'root': str(pasta), 'token': 'segredo'}), encoding='utf-8')
        with patch.dict(os.environ, {'REMOTE_EXPLORER_ROOT': ''}):
            agente = Agente(configuracao, informar=lambda mensagem: None)
        nomes = [item['name'] for item in agente.explorador.listar(agente.explorador.raiz)['items']]
        self.assertNotIn('agent_config.json', nomes)
        with self.assertRaises(AcessoNegado):
            agente.explorador.enviar_download('agent_config.json', MIB, MIB, lambda t: None, lambda *a: None)
        with self.assertRaises(AcessoNegado):
            agente.compartilhamentos.executar({'command': 'delete', 'path': 'agent_config.json', 'confirmed': True})

    def test_configuracao_antiga_com_root(self):
        configuracao = self.pasta / 'antiga' / 'agent_config.json'
        configuracao.parent.mkdir()
        raiz = self.pasta / 'raiz_antiga'
        configuracao.write_text(json.dumps({'server': 'http://127.0.0.1:5000', 'root': str(raiz)}), encoding='utf-8')
        with patch.dict(os.environ, {'REMOTE_EXPLORER_ROOT': ''}):
            agente = Agente(configuracao, informar=lambda mensagem: None)
        self.assertEqual(agente.compartilhamentos.resumo(), [{'id': 'default', 'label': 'Pasta compartilhada', 'mode': 'read_write'}])
        self.assertEqual(agente.explorador.raiz, raiz.resolve())
        configuracao.write_text(json.dumps({'root': str(Path(self.pasta.anchor))}), encoding='utf-8')
        with patch.dict(os.environ, {'REMOTE_EXPLORER_ROOT': ''}):
            with self.assertRaises(ValueError):  # raiz digitada nunca vira disco inteiro sem consentimento
                Agente(configuracao, informar=lambda mensagem: None)

    def test_paginacao(self):
        pasta = self.explorador.raiz / 'muitos'
        pasta.mkdir()
        for numero in range(25):
            (pasta / f'arquivo_{numero:02}.txt').write_text('x', encoding='utf-8')
        (pasta / 'subpasta').mkdir()
        primeira = self.operar('list_dir', 'muitos', limit=10)['result']
        self.assertEqual((primeira['total'], len(primeira['items']), primeira['has_more']), (26, 10, True))
        self.assertEqual(primeira['items'][0]['name'], 'subpasta')
        ultima = self.operar('list_dir', 'muitos', offset=20, limit=10)['result']
        self.assertEqual((len(ultima['items']), ultima['has_more']), (6, False))
        self.assertEqual(ultima['items'][-1]['name'], 'arquivo_24.txt')

    def test_agente_http_real_transfere_9_mib_e_limpa_parcial(self):
        servidor = make_server('127.0.0.1', 0, self.aplicacao, threaded=True)
        tarefa = threading.Thread(target=servidor.serve_forever, daemon=True)
        tarefa.start()
        configuracao = self.pasta / 'config_http' / 'agent_config.json'
        convite = self.postar('/api/enrollments', {}).json['token']
        ambiente = {'REMOTE_EXPLORER_SERVER': f'http://127.0.0.1:{servidor.server_port}',
                    'REMOTE_EXPLORER_ROOT': str(self.pasta / 'raiz_transferencia'), 'REMOTE_EXPLORER_ENROLLMENT': convite}
        try:
            with patch.dict(os.environ, ambiente):
                agente = Agente(configuracao, informar=lambda mensagem: None)
                agente.registrar()
                self.identificador = agente.dados['agent_id']
                conteudo = conteudo_binario(9 * MIB, 'http')
                resposta = self.criar_upload('nove.bin', conteudo)
                transferencia, bloco = resposta.json['transfer_id'], resposta.json['chunk_size']
                for indice in range(total_chunks(len(conteudo), bloco)):
                    self.enviar_bloco(transferencia, indice, conteudo[indice * bloco:(indice + 1) * bloco])
                self.postar(f'/api/transfers/{transferencia}/finalize', {})
                agente.executar_ciclo()
                self.assertEqual(self.cliente.get(f'/api/transfers/{transferencia}').json['status'], 'done')
                self.assertEqual(sha((agente.explorador.raiz / 'nove.bin').read_bytes()), sha(conteudo))
                download = self.postar(f'/api/agents/{self.identificador}/transfers',
                                       {'direction': 'download', 'share_id': 'default', 'path': 'nove.bin'}).json['transfer_id']
                agente.executar_ciclo()
                estado = self.cliente.get(f'/api/transfers/{download}').json
                self.assertEqual(estado['status'], 'done', estado)
                resposta = self.cliente.get(f'/api/transfers/{download}/download')
                self.assertEqual(sha(resposta.get_data()), sha(conteudo))
                resposta.close()
                self.assertNotIn('pending', json.loads(configuracao.read_text()))
                # Reinício após queda no meio de um upload: o parcial é apagado e nada é regravado.
                parcial = agente.explorador.raiz / '.x.bin.0000.part'
                parcial.write_bytes(b'incompleto')
                agente.dados['pending'] = {'id': '00000000-0000-4000-8000-000000000000', 'response': None, 'part': str(parcial)}
                agente.enviar_pendente()
                self.assertFalse(parcial.exists())
        finally:
            servidor.shutdown()
            servidor.server_close()
            tarefa.join(timeout=5)


if __name__ == '__main__':
    unittest.main(verbosity=2)
