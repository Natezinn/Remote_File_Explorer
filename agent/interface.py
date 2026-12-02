import os
import queue
import re
import string
import sys
import threading
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.agent import Agente, bloquear_instancia
from agent.arquivos import MAXIMO_COMPARTILHAMENTOS, caminho_unc, raiz_ampla
from agent.config import caminho_configuracao, ler_configuracao, obter_compartilhamentos, salvar_configuracao

AVISO_DISCO = (
    'Você está prestes a compartilhar o DISCO INTEIRO {unidade} deste computador em modo SOMENTE LEITURA.\n\n'
    '• Usuários autorizados no servidor poderão navegar, pesquisar e BAIXAR qualquer arquivo que a conta '
    'do Windows que executa este agente consiga ler (documentos, fotos, downloads etc.).\n'
    '• Não será possível enviar, renomear, mover, copiar ou excluir nada neste compartilhamento.\n'
    '• As permissões do Windows continuam valendo; nada é elevado e o compartilhamento administrativo C$ '
    'não é usado.\n'
    '• O token deste agente, chaves privadas e pastas de credenciais conhecidas ficam bloqueados.\n\n'
    'Confirma o compartilhamento do disco {unidade}?'
)


def gerar_id(rotulo, existentes):
    base = unicodedata.normalize('NFKD', rotulo).encode('ascii', 'ignore').decode().lower()
    base = re.sub(r'[^a-z0-9]+', '-', base).strip('-')[:28] or 'pasta'
    identificador, numero = base, 2
    while identificador in existentes:
        identificador, numero = f'{base}-{numero}', numero + 1
    return identificador


def unidades_disponiveis():
    if os.name != 'nt':
        return ['/']
    return [f'{letra}:\\' for letra in string.ascii_uppercase if Path(f'{letra}:\\').exists()]


class JanelaAgente:
    def __init__(self):
        self.janela = tk.Tk()
        self.janela.title('Remote File Explorer — Agente')
        self.janela.geometry('820x680')
        self.caminho = caminho_configuracao()
        self.dados = ler_configuracao(self.caminho)
        try:
            self.compartilhamentos = [dict(item) for item in obter_compartilhamentos(self.dados)]
        except (TypeError, ValueError):
            self.compartilhamentos = []
        self.agente = None
        self.tarefa = None
        self.mensagens = queue.Queue()
        self.campos = {}
        painel = ttk.Frame(self.janela, padding=20)
        painel.pack(fill='both', expand=True)
        ttk.Label(painel, text='Conectar computador autorizado', font=('Segoe UI', 18)).pack(anchor='w', pady=(0, 12))
        for rotulo, chave, padrao in [
            ('Servidor', 'server', 'http://127.0.0.1:5000'),
            ('Código de cadastro (somente na primeira conexão)', 'enrollment_token', ''),
            ('Certificado confiável / CA (opcional)', 'ca', ''),
        ]:
            ttk.Label(painel, text=rotulo).pack(anchor='w')
            linha = ttk.Frame(painel)
            linha.pack(fill='x', pady=(2, 8))
            variavel = tk.StringVar(value=self.dados.get(chave, padrao))
            self.campos[chave] = variavel
            ttk.Entry(linha, textvariable=variavel, show='*' if chave == 'enrollment_token' else '').pack(side='left', fill='x', expand=True)
            if chave == 'ca':
                ttk.Button(linha, text='Escolher', command=self.escolher_certificado).pack(side='right')

        ttk.Label(painel, text='Compartilhamentos autorizados neste computador', font=('Segoe UI', 11, 'bold')).pack(anchor='w', pady=(6, 2))
        ttk.Label(painel, text='Somente o que estiver nesta lista aparece no navegador. O caminho local nunca é enviado ao servidor.',
                  foreground='#555').pack(anchor='w')
        self.tabela = ttk.Treeview(painel, columns=('nome', 'pasta', 'modo'), show='headings', height=5, selectmode='browse')
        for coluna, titulo, largura in (('nome', 'Nome exibido', 170), ('pasta', 'Pasta local', 380), ('modo', 'Modo', 170)):
            self.tabela.heading(coluna, text=titulo)
            self.tabela.column(coluna, width=largura, anchor='w')
        self.tabela.pack(fill='x', pady=(6, 4))
        acoes = ttk.Frame(painel)
        acoes.pack(fill='x', pady=(0, 8))
        ttk.Button(acoes, text='Adicionar pasta…', command=self.adicionar_pasta).pack(side='left')
        ttk.Button(acoes, text='Compartilhar disco inteiro (somente leitura)…', command=self.adicionar_disco).pack(side='left', padx=6)
        ttk.Button(acoes, text='Alternar leitura/escrita', command=self.alternar_modo).pack(side='left')
        ttk.Button(acoes, text='Remover', command=self.remover).pack(side='left', padx=6)

        botoes = ttk.Frame(painel)
        botoes.pack(fill='x', pady=6)
        self.botao_iniciar = ttk.Button(botoes, text='Salvar e iniciar', command=self.iniciar)
        self.botao_iniciar.pack(side='left')
        ttk.Button(botoes, text='Parar agente', command=self.parar).pack(side='left', padx=8)
        self.registro = tk.Text(painel, height=7, wrap='word', state='disabled')
        self.registro.pack(fill='both', expand=True)
        self.atualizar_tabela()
        self.janela.protocol('WM_DELETE_WINDOW', self.fechar)
        self.janela.after(250, self.atualizar)

    # ----- compartilhamentos ----------------------------------------------------------
    def atualizar_tabela(self):
        self.tabela.delete(*self.tabela.get_children())
        for item in self.compartilhamentos:
            modo = 'Somente leitura' if item.get('mode') == 'read' else 'Leitura e escrita'
            if item.get('allow_volume_root'):
                modo += ' (disco inteiro)'
            self.tabela.insert('', 'end', iid=item['id'], values=(item.get('label', item['id']), item.get('path', ''), modo))

    def selecionado(self):
        escolha = self.tabela.selection()
        if not escolha:
            messagebox.showinfo('Compartilhamentos', 'Selecione um compartilhamento na lista.')
            return None
        return next(item for item in self.compartilhamentos if item['id'] == escolha[0])

    def bloqueado_em_execucao(self):
        if self.tarefa and self.tarefa.is_alive():
            messagebox.showinfo('Agente em execução', 'Pare o agente antes de alterar os compartilhamentos.')
            return True
        return False

    def limite_atingido(self):
        if len(self.compartilhamentos) >= MAXIMO_COMPARTILHAMENTOS:
            messagebox.showerror('Limite', f'Use no máximo {MAXIMO_COMPARTILHAMENTOS} compartilhamentos.')
            return True
        return False

    def adicionar_pasta(self):
        if self.bloqueado_em_execucao() or self.limite_atingido():
            return
        escolha = filedialog.askdirectory(title='Escolha a pasta a compartilhar')
        if not escolha:
            return
        if caminho_unc(escolha):
            messagebox.showerror('Pasta inválida', 'Caminhos de rede (\\\\SERVIDOR\\C$) não são aceitos. Escolha uma pasta local.')
            return
        pasta = Path(escolha).resolve()
        if raiz_ampla(pasta):
            self.confirmar_disco(pasta)
            return
        escrita = messagebox.askyesno(
            'Permitir escrita?',
            f'Compartilhar “{pasta}”.\n\nPermitir que usuários com permissão de edição ENVIEM, RENOMEIEM, MOVAM, '
            'COPIEM e EXCLUAM arquivos nesta pasta?\n\nSim = leitura e escrita · Não = somente leitura')
        rotulo = simpledialog.askstring('Nome exibido', 'Nome exibido no navegador:', initialvalue=pasta.name or str(pasta),
                                        parent=self.janela) or pasta.name or 'Pasta'
        rotulo = rotulo.strip()[:60] or 'Pasta'
        self.compartilhamentos.append({'id': gerar_id(rotulo, {item['id'] for item in self.compartilhamentos}),
                                       'label': rotulo, 'path': str(pasta), 'mode': 'read_write' if escrita else 'read',
                                       'allow_volume_root': False})
        self.atualizar_tabela()

    def adicionar_disco(self):
        if self.bloqueado_em_execucao() or self.limite_atingido():
            return
        unidades = unidades_disponiveis()
        padrao = 'C:\\' if 'C:\\' in unidades else (unidades[0] if unidades else '')
        escolha = simpledialog.askstring('Disco inteiro', f'Unidades disponíveis: {", ".join(unidades)}\n\nDigite a unidade:',
                                         initialvalue=padrao, parent=self.janela)
        if not escolha:
            return
        escolha = escolha.strip().upper()
        if re.fullmatch(r'[A-Z]:?\\?', escolha):
            escolha = f'{escolha[0]}:\\'
        if escolha not in unidades:
            messagebox.showerror('Unidade inválida', 'Escolha uma das unidades locais listadas.')
            return
        self.confirmar_disco(Path(escolha))

    def confirmar_disco(self, raiz):
        unidade = str(raiz)
        if any(Path(item['path']) == raiz for item in self.compartilhamentos):
            messagebox.showinfo('Compartilhamentos', f'{unidade} já está na lista.')
            return
        if not messagebox.askyesno('Confirmar acesso ao disco inteiro', AVISO_DISCO.format(unidade=unidade), icon='warning'):
            return
        if raiz == Path(raiz.anchor):
            letra = unidade[0].upper() if os.name == 'nt' else '/'
            rotulo, sugestao = (f'Disco local ({letra}:)', f'disco-{letra.lower()}') if os.name == 'nt' else ('Disco (/)', 'disco')
        else:
            rotulo, sugestao = 'Pasta pessoal', 'pasta-pessoal'
        self.compartilhamentos.append({
            'id': gerar_id(sugestao, {item['id'] for item in self.compartilhamentos}), 'label': rotulo,
            'path': unidade, 'mode': 'read', 'allow_volume_root': True,
            'confirmed_at': datetime.now(timezone.utc).isoformat(timespec='seconds')})
        self.atualizar_tabela()
        self.mensagens.put(f'Disco {unidade} autorizado localmente em modo somente leitura.')

    def alternar_modo(self):
        item = self.selecionado()
        if not item or self.bloqueado_em_execucao():
            return
        if item.get('allow_volume_root'):
            messagebox.showerror('Somente leitura', 'Disco inteiro e pasta pessoal só podem ser compartilhados em modo somente leitura.')
            return
        if item['mode'] == 'read':
            if not messagebox.askyesno('Permitir escrita?', f'Permitir envio, renomeação, movimentação, cópia e exclusão em “{item["label"]}”?'):
                return
            item['mode'] = 'read_write'
        else:
            item['mode'] = 'read'
        self.atualizar_tabela()

    def remover(self):
        item = self.selecionado()
        if item and not self.bloqueado_em_execucao() and messagebox.askyesno(
                'Remover', f'Parar de compartilhar “{item["label"]}”? Nenhum arquivo será apagado.'):
            self.compartilhamentos.remove(item)
            self.atualizar_tabela()

    def escolher_certificado(self):
        escolha = filedialog.askopenfilename()
        if escolha:
            self.campos['ca'].set(escolha)

    # ----- execução -------------------------------------------------------------------
    def iniciar(self):
        if self.tarefa and self.tarefa.is_alive():
            return
        if not self.compartilhamentos:
            messagebox.showerror('Configuração inválida', 'Adicione pelo menos um compartilhamento.')
            return
        try:
            with bloquear_instancia(self.caminho):
                dados = ler_configuracao(self.caminho)
                dados.update({chave: campo.get().strip() for chave, campo in self.campos.items()})
                dados['shares'] = self.compartilhamentos
                dados.pop('root', None)  # migração: a configuração antiga vira a lista de compartilhamentos
                salvar_configuracao(self.caminho, dados)
            self.agente = Agente(self.caminho, self.mensagens.put)
        except (OSError, ValueError) as erro:
            messagebox.showerror('Configuração inválida', str(erro))
            return
        self.botao_iniciar.configure(state='disabled')
        self.tarefa = threading.Thread(target=self.executar, daemon=True)
        self.tarefa.start()

    def executar(self):
        try:
            self.agente.executar()
        except Exception as erro:
            self.mensagens.put(f'Agente encerrado: {erro}')
        finally:
            self.mensagens.put('Agente parado.')

    def parar(self):
        if self.agente:
            self.agente.parar.set()
            self.mensagens.put('Encerrando após a operação atual...')

    def atualizar(self):
        while not self.mensagens.empty():
            self.registro.configure(state='normal')
            self.registro.insert('end', self.mensagens.get_nowait() + '\n')
            if int(self.registro.index('end-1c').split('.')[0]) > 200:
                self.registro.delete('1.0', '50.0')
            self.registro.see('end')
            self.registro.configure(state='disabled')
        if self.tarefa and not self.tarefa.is_alive():
            self.botao_iniciar.configure(state='normal')
        self.janela.after(250, self.atualizar)

    def fechar(self):
        if self.tarefa and self.tarefa.is_alive():
            self.parar()
            messagebox.showinfo('Encerrando', 'Aguarde a mensagem “Agente parado” antes de fechar a janela.')
        else:
            self.janela.destroy()


if __name__ == '__main__':
    JanelaAgente().janela.mainloop()
