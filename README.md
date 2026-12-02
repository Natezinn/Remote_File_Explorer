# Remote File Explorer

Projeto acadêmico completo de **Sistemas Operacionais**, desenvolvido em Python, Flask, SQLite, HTML, CSS e JavaScript puro. Um navegador solicita operações ao servidor; um agente autorizado executa essas operações nos **compartilhamentos** autorizados pelo dono do computador remoto — uma pasta específica ou, com confirmação local, o disco `C:\` inteiro em modo somente leitura.

Esta versão reúne as quatro etapas do enunciado. As restrições da primeira entrega foram substituídas pelas funcionalidades das etapas seguintes, mas o acesso continua limitado aos compartilhamentos autorizados localmente no agente. O projeto não oferece terminal remoto, execução de programas, captura de tela, webcam ou controle do computador.

### Download

- **Código-fonte:** `git clone https://github.com/Natezinn/Remote_File_Explorer.git` (ou **Code → Download ZIP** nesta página).
- **Executáveis do agente (`.exe`, Windows x64):** na página de [Releases](https://github.com/Natezinn/Remote_File_Explorer/releases/latest). Os `.exe` não ficam no código do repositório; também podem ser gerados com `scripts/gerar_executavel.ps1` (seção 8).

Para começar rápido, siga a seção 2.

As variáveis e funções próprias têm nomes em português. Nomes de tabelas, campos JSON e comandos da API foram mantidos em inglês para conservar o protocolo do enunciado. Os comentários no código foram reduzidos; a explicação está neste documento.

## 1. O que foi implementado

| Etapa | Funcionalidades |
|---|---|
| 1 | Cadastro com UUID persistente, heartbeat, online/offline, fila SQLite, listagem e navegação dentro da raiz compartilhada |
| 2 | Upload, download, pesquisa recursiva por nome, tamanho, data, ícones, breadcrumbs e interface responsiva |
| 3 | Criar pasta, renomear, copiar, mover e excluir arquivos/pastas, confirmação de exclusão e bloqueio de sobrescrita |
| 4 | Login, usuários, permissões por computador, tokens individuais, revogação, HTTPS configurável, auditoria, configuração gráfica, geração de EXE, instalador por usuário e controle de concorrência |
| 5 | **Vários compartilhamentos por agente** (`read` / `read_write`), **disco `C:\` inteiro em somente leitura** com consentimento local, proteção de credenciais, paginação, e **transferências binárias por blocos de 4 MiB** (até 1 GiB por padrão) com SHA-256, progresso, cancelamento e retomada |

Não é necessário instalar Node.js, React ou um servidor de banco de dados. A interface não depende de CDN nem de bibliotecas externas.

## 2. Começar em um computador — Windows / PowerShell

Requisito: **Python 3.12 ou superior**, com pip e Tcl/Tk, instalado no Windows. Tcl/Tk é necessário apenas para a interface gráfica do agente. Marque essas opções no instalador do Python. Abra dois terminais na pasta do projeto (`Remote_File_Explorer`, clonada ou extraída do ZIP do GitHub).

### Instalar as dependências

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Os exemplos usam diretamente o Python do ambiente virtual, sem precisar mudar a política de execução do PowerShell para ativá-lo.

### Terminal 1: servidor

```powershell
.\.venv\Scripts\python.exe server/app.py
```

Na primeira execução, informe um nome de administrador com 3 a 50 caracteres. **O login é feito apenas pelo nome de usuário, sem senha** (escolha deste projeto; ver seção 10). O banco, as tabelas e a chave de sessão são criados automaticamente em `server/data/`.

Abra [http://127.0.0.1:5000](http://127.0.0.1:5000), faça login e encontre o painel **Administração → Gerar código de cadastro**. Sem um agente cadastrado e autorizado, a tela informa que não há computadores conectados.

### Terminal 2: agente

Copie o código recém-gerado e substitua o texto abaixo:

```powershell
$env:REMOTE_EXPLORER_ENROLLMENT="COLE_O_CODIGO_GERADO"
.\.venv\Scripts\python.exe agent/agent.py
```

O código vale por dez minutos e pode ser usado uma única vez. O agente recebe um UUID e um token permanente próprio. O código de cadastro não precisa ser informado novamente nas próximas execuções.

Sem configuração, o agente usa um único compartilhamento `default` em `%USERPROFILE%\RemoteExplorerDemo` (leitura e escrita). Somente nessa pasta de demonstração ele cria `documentos/` e `exemplo.txt`, se ainda não existirem; em qualquer outro compartilhamento — e nunca em `C:\` — nada é criado automaticamente.

Em alguns segundos, o computador aparece como **ONLINE**. Clique em **Abrir arquivos**. Para encerrar os processos, use `Ctrl+C` em cada terminal. O computador passa a OFFLINE após cerca de 15 segundos sem heartbeat.

Também é possível instalar cada componente separadamente:

```powershell
python -m pip install -r server/requirements.txt
python server/app.py
```

```powershell
python -m pip install -r agent/requirements.txt
python agent/agent.py
```

## 3. Agente com configuração gráfica

```powershell
.\.venv\Scripts\python.exe agent/interface.py
```

Preencha o servidor e informe o código de cadastro no primeiro uso. O campo de certificado é opcional para HTTP e necessário quando o HTTPS usa um certificado local. Na lista **Compartilhamentos autorizados neste computador**:

- **Adicionar pasta…** escolhe uma pasta local, pergunta se ela aceita escrita (`read_write`) ou só leitura (`read`) e o nome exibido no navegador.
- **Compartilhar disco inteiro (somente leitura)…** pede a unidade (por exemplo `C:`) e mostra uma confirmação explícita do risco. Só depois dessa confirmação **local** o agente grava `allow_volume_root: true` e a data em `confirmed_at`. Não existe rota da API capaz de habilitar isso remotamente.
- **Alternar leitura/escrita** e **Remover** editam a lista (com o agente parado). Disco inteiro e pasta pessoal nunca podem virar `read_write`.

Clique em **Salvar e iniciar**. Uma configuração antiga com apenas `root` é convertida automaticamente no compartilhamento `default`.

O botão **Parar agente** solicita o encerramento depois da operação em andamento. Aguarde “Agente parado” antes de fechar a janela. A interface mostra os eventos sem bloquear a janela enquanto a comunicação ocorre em outra thread.

Variáveis de ambiente têm prioridade sobre os campos salvos. Se um campo parecer não surtir efeito, remova a variável correspondente do terminal com `Remove-Item Env:NOME_DA_VARIAVEL` ou abra o programa em um terminal sem ela.

A configuração fica em `%LOCALAPPDATA%\RemoteFileExplorer\agent_config.json`. Ela contém o UUID, o token, a lista de compartilhamentos e, quando necessário, metadados de um resultado aguardando reenvio (nunca bytes de arquivos). Mesmo que `C:\` inteiro seja compartilhado, essa pasta, o próprio arquivo, o `.lock`/`.tmp` e o certificado configurado ficam **bloqueados** para leitura e escrita remotas (ver seção 10). Não copie esse arquivo para outro computador nem o compartilhe com outros usuários.

Exemplo de configuração com dois compartilhamentos:

```json
{
  "server": "https://192.168.0.10:5000",
  "shares": [
    {"id": "disco-c", "label": "Disco local (C:)", "path": "C:\\", "mode": "read",
     "allow_volume_root": true, "confirmed_at": "2026-12-01T13:00:00+00:00"},
    {"id": "projetos", "label": "Projetos", "path": "D:\\Projetos", "mode": "read_write"}
  ]
}
```

`id` aceita letras minúsculas, números, `-` e `_` (até 32). O caminho (`path`) nunca é enviado ao servidor: o navegador só conhece `id`, `label` e `mode`.

### `C:\` não é `C$`

`C:\` é a raiz local do volume. `C$` é o **compartilhamento administrativo SMB** (`\\COMPUTADOR\C$`), que depende de credenciais de administrador na rede. Este projeto **não usa `C$`**: o agente, que já roda no computador de destino, abre `C:\` com as APIs normais de arquivos, com as permissões da conta do Windows que o executa. Não é preciso ativar compartilhamentos administrativos, fornecer senha de administrador, contornar o UAC ou alterar ACLs. Caminhos UNC como `\\SERVIDOR\C$` são recusados tanto na configuração quanto na API. Itens que a conta não pode ler aparecem com 🔒 e a mensagem “Acesso negado pelo Windows”.

## 4. Testar em dois computadores da mesma rede

Exemplo: computador A como servidor e computador B como agente.

### Computador A

1. Instale as dependências do servidor e execute `python server/app.py`.
2. Execute `ipconfig` em outro terminal.
3. Localize **Endereço IPv4** do adaptador Wi-Fi ou Ethernet em uso; por exemplo, `192.168.0.10`. Não utilize o gateway, o endereço de uma VPN ou `127.0.0.1`.
4. Acesse a página, entre com o administrador e gere um código de cadastro.

O servidor escuta `0.0.0.0:5000` por padrão. Esse é um endereço de escuta; no navegador, utilize o IPv4 real do servidor.

### Computador B

Copie o projeto, instale o Python e execute:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r agent/requirements.txt
$env:REMOTE_EXPLORER_SERVER="http://192.168.0.10:5000"
$env:REMOTE_EXPLORER_ROOT="C:\PastaTeste"
$env:REMOTE_EXPLORER_ENROLLMENT="COLE_O_CODIGO_GERADO_NO_SERVIDOR"
.\.venv\Scripts\python.exe agent/agent.py
```

Escolha uma pasta em que o usuário do Windows tenha permissão de leitura e escrita. Também é possível preencher esses valores na interface gráfica. Copie as pastas `agent/` e `comum/` juntas se não quiser copiar o projeto inteiro.

No navegador de qualquer um dos computadores, acesse `http://192.168.0.10:5000` e faça login. O agente só inicia conexões de saída; não precisa abrir uma porta de entrada no computador B.

### Firewall e rede

Se a conexão não funcionar, verifique se ambos estão na mesma rede, se o roteador permite comunicação entre clientes e se o firewall do computador A permite a porta TCP 5000. Em redes Windows classificadas como **Privadas**, uma regra restrita à sub-rede local pode ser criada pelo administrador, em PowerShell elevado:

```powershell
New-NetFirewallRule -DisplayName "Remote File Explorer - Rede local" -Direction Inbound -Action Allow -Protocol TCP -LocalPort 5000 -Profile Private -RemoteAddress LocalSubnet
```

Para remover a regra depois da apresentação:

```powershell
Remove-NetFirewallRule -DisplayName "Remote File Explorer - Rede local"
```

O projeto não cria regras de firewall automaticamente. Não é necessário redirecionar portas no roteador. Para testar a porta no computador B:

```powershell
Test-NetConnection 192.168.0.10 -Port 5000
```

HTTP serve à demonstração com dados fictícios em uma rede controlada. Para proteger credenciais e arquivos durante o tráfego, configure HTTPS como na seção 7.

## 5. Como usar a interface

| Ação | Uso |
|---|---|
| Navegar | Clique na pasta, em **Voltar** ou nos segmentos do caminho |
| Atualizar | **Atualizar pasta** solicita uma listagem nova ao agente |
| Pesquisar | Busca parte do nome, sem diferenciar maiúsculas, na pasta atual e nas subpastas |
| Compartilhamento | Escolha no seletor (`Disco local (C:) · somente leitura`, `Projetos · leitura e escrita`…). O caminho exibido começa pelo nome do compartilhamento |
| Enviar | Escolha um arquivo (até 1 GiB por padrão); ele é lido com `File.slice()` em blocos de 4 MiB e enviado como `application/octet-stream`. O painel mostra “Enviando 28%”, bytes, **Cancelar** e, após falha de rede, **Retomar envio** (só os blocos ausentes) |
| Baixar | Clique em **Baixar**; o agente lê o arquivo em blocos e os envia ao servidor. Após a conferência do SHA-256, o navegador inicia o download pela URL autenticada |
| Páginas | Pastas com mais de 500 itens mostram **Página anterior / Próxima página** |
| Criar pasta | Informe o nome; a pasta pai precisa existir |
| Renomear | Informe somente o novo nome; o arquivo permanece na mesma pasta |
| Copiar / mover | Informe o caminho completo do destino relativo à raiz, incluindo o nome final |
| Excluir | Confirme a exclusão permanente; pastas incluem todo o conteúdo e não vão para a lixeira |

Exemplo de cópia: origem `documentos/relatorio.txt`, destino `entregas/relatorio-copia.txt`. Crie `entregas` antes. Para copiar uma pasta, use origem `documentos` e destino `documentos-copia`. O destino não pode existir nem ficar dentro da própria origem.

Os caminhos usam `/`, embora a API normalize `\`. A raiz é `.`. A listagem e a pesquisa mostram metadados; o conteúdo só é transferido em upload/download. Os arquivos baixados não são executados pelo projeto.

### Usuários e permissões

- **Administrador:** acessa todos os agentes ativos, cria usuários, gera códigos, define permissões e consulta auditoria.
- **Usuário comum:** começa sem acesso a computadores. O administrador define acesso separadamente para cada agente.
- **Leitura:** listar, navegar, pesquisar e baixar.
- **Leitura e edição:** leitura, upload, criar pasta, renomear, copiar, mover e excluir — **somente em compartilhamentos `read_write`**. Em um compartilhamento `read` (como o disco `C:`), os botões de escrita ficam ocultos e o servidor responde `403` mesmo para chamadas diretas à API; o agente confere o modo novamente antes de agir.
- **Remover acesso:** impede novos comandos e bloqueia a entrega de comandos pendentes; não desfaz uma operação já entregue ao agente.

Para autorizar alguém, crie o usuário e depois use **Definir acesso**. O formulário aplica a permissão escolhida; ele não é uma listagem histórica das permissões. A auditoria registra as alterações.

**Revogar** desativa o token de um agente. Para cadastrar esse computador novamente, pare o agente, preserve a pasta de arquivos, use outro arquivo de configuração e gere outro código. Não reutilize a identidade revogada.

Para redefinir um administrador pelo console do servidor:

```powershell
.\.venv\Scripts\python.exe server/app.py --redefinir-admin
```

Pare o servidor anterior antes de executar esse comando. Informe outro nome para criar outro administrador (ou o mesmo nome para torná-lo administrador novamente). O comando exige acesso local ao computador do servidor. Sessões previamente abertas permanecem válidas até o logout ou a expiração; para invalidá-las em uma recuperação administrativa, pare o servidor e substitua sua chave de sessão antes de reiniciar.

## 6. Arquitetura e funcionamento do código

```text
Navegador
   │ HTTP/HTTPS + sessão + token CSRF
   ▼
Servidor Flask ─────────── SQLite
   ▲                      usuários, agentes, permissões,
   │ HTTP/HTTPS           fila e auditoria
   │ token individual
Agente Python
   │ pathlib / shutil / arquivos binários
   ▼
Compartilhamentos autorizados localmente (ex.: C:\ somente leitura, D:\Projetos leitura e escrita)
```

### Transferência por blocos

```text
UPLOAD
Navegador --PUT /api/transfers/<id>/chunks/<n> (4 MiB binário)--> Servidor (arquivo temporário opaco)
Navegador --POST /finalize--> Servidor confere blocos + SHA-256 e enfileira comando leve {transfer_id}
Agente (polling) --GET /api/agent/transfers/<id>/chunks/<n>--> grava ".<nome>.<id>.part" na pasta destino
Agente confere tamanho + SHA-256, fsync, rename atômico sem sobrescrever --> resultado

DOWNLOAD
Navegador --POST /api/agents/<id>/transfers {direction: download}--> fila (comando leve)
Agente lê em blocos --POST /begin {size}, PUT /api/agent/transfers/<id>/chunks/<n>--> Servidor
Agente envia SHA-256 final; servidor recalcula e compara --> status done
Navegador --GET /api/transfers/<id>/download--> arquivo binário (send_file, com suporte a Range)
```

O banco guarda **apenas metadados** (tabelas `transfers` e `transfer_chunks`: estado, tamanho, SHA-256 de cada bloco e nome interno opaco). Os bytes ficam em `server/data/transfers/<32 hex>.part`, nome gerado pelo servidor e nunca derivado do nome do arquivo. Nenhum fluxo usa Base64, `commands.parameters`, `commands.result`, sessão Flask, logs ou `agent_config.json` para conteúdo.

O navegador não acessa o disco do computador remoto. O servidor também não abre essa pasta. Apenas o processo do agente faz isso, com as permissões do usuário que o iniciou.

### Ciclo de uma operação

1. O navegador envia uma operação autenticada, por exemplo `list_dir` com `path: "."`.
2. O servidor valida sessão, CSRF, permissão, comando e caminho.
3. Uma linha entra na tabela `commands` com estado `pending` e UUID.
4. A cada dois segundos, o agente consulta `/commands/next` com seu token.
5. Uma transação `BEGIN IMMEDIATE` seleciona o próximo comando e o marca `processing`. A permissão do solicitante é conferida novamente. Há somente um comando em processamento por agente.
6. O agente grava localmente o identificador da operação antes de executá-la.
7. `Explorador.executar()` valida o pedido de novo, resolve o caminho e chama a operação de arquivos.
8. O agente salva o resultado localmente e o envia ao servidor com `done` ou `error`.
9. O servidor registra o resultado (para transferências, confere a integridade antes) e grava o evento de auditoria.
10. O navegador consulta o resultado a cada 800 ms e atualiza a tela.

Em paralelo, uma thread do agente envia heartbeat a cada cinco segundos. O servidor considera o computador online por quinze segundos desde o último contato. As datas do banco são timestamps UTC e a interface as apresenta no fuso do navegador.

### Estrutura e responsabilidades

```text
remote_file_explorer/
├── README.md
├── requirements.txt
├── requirements-opcionais.txt
├── .gitignore
├── comum/
│   ├── __init__.py
│   └── protocolo.py
├── server/
│   ├── __init__.py
│   ├── app.py
│   ├── database.py
│   ├── transferencias.py
│   ├── requirements.txt
│   ├── templates/index.html
│   └── static/
│       ├── style.css
│       └── script.js
├── agent/
│   ├── __init__.py
│   ├── agent.py
│   ├── arquivos.py
│   ├── config.py
│   ├── interface.py
│   └── requirements.txt
├── scripts/
│   ├── gerar_certificado.py
│   └── gerar_executavel.ps1
├── instalador/
│   └── instalar.ps1
├── dist/
│   ├── RemoteFileExplorerAgente.exe
│   └── RemoteFileExplorerConsole.exe
└── tests/
    ├── __init__.py
    └── test_projeto.py
```

`dist/` contém os executáveis quando gerados (não é versionada; os EXEs prontos ficam em Releases); `server/data/`, `build/`, `.venv/` e certificados são arquivos de execução/build, não código-fonte.

| Arquivo | Responsabilidade |
|---|---|
| `comum/protocolo.py` | Lista os comandos aceitos, normaliza caminhos, valida `share_id`, `transfer_id`, SHA-256, paginação e os limites configuráveis de bloco/transferência |
| `server/app.py` | Cria o Flask, configura sessão, autentica usuários/agentes, implementa endpoints e inicializa o administrador |
| `server/database.py` | Cria/migra as tabelas, gerencia conexões/transações, expira comandos e transferências por inatividade e grava auditoria |
| `server/transferencias.py` | Área temporária: grava blocos por deslocamento, lê blocos, calcula SHA-256 em fluxo e limpa órfãos |
| `server/templates/index.html` | Estrutura semântica da tela de login, computadores, arquivos e administração |
| `server/static/style.css` | Aparência, estados visuais e adaptação para telas menores |
| `server/static/script.js` | Requisições, polling, navegação e interação com formulários; insere nomes com `textContent` |
| `agent/agent.py` | Registro, token, heartbeat, fila, blocos HTTP com timeout/retry, resultado persistido e limpeza de parciais após queda |
| `agent/arquivos.py` | `Compartilhamentos` (vários `Explorador`), raiz de volume com consentimento, bloqueio de credenciais, paginação e upload/download em blocos |
| `agent/config.py` | Lê ambiente/JSON e grava configuração atomicamente com arquivo temporário |
| `agent/interface.py` | Janela Tkinter para configurar, iniciar, parar e acompanhar o agente |
| `scripts/gerar_certificado.py` | Gera certificado local para demonstração HTTPS |
| `scripts/gerar_executavel.ps1` | Empacota as versões gráfica e de console com PyInstaller |
| `instalador/instalar.ps1` | Instala os EXEs para o usuário atual e cria atalho; também desinstala |
| `tests/test_projeto.py` | Testes de integração, autenticação, caminhos, concorrência e recuperação de falhas |
| `__init__.py` | Identifica as pastas como pacotes Python |
| `requirements*.txt` | Dependências principais e ferramentas opcionais |
| `.gitignore` | Exclui credenciais, banco, certificados, ambiente virtual e builds do controle de versão |

### Banco de dados

| Tabela | Conteúdo |
|---|---|
| `agents` | UUID, nome, hash do token, estado ativo, último contato, criação e `shares` (id, rótulo e modo informados pelo agente) |
| `commands` | UUID, agente, usuário, comando, caminho, parâmetros pequenos, estado, resultado e tempos (`updated_at` renova o prazo quando há progresso) |
| `transfers` | UUID, agente, usuário, comando, compartilhamento, direção, caminho, tamanho, SHA-256, bloco, estado, bytes recebidos, nome interno opaco e erro |
| `transfer_chunks` | Índice, tamanho e SHA-256 de cada bloco confirmado (permite retomada e reenvio idempotente) |
| `users` | Nome único, perfil e criação (a coluna `password_hash` foi mantida só por compatibilidade e não é usada) |
| `permissions` | Relação usuário/agente e permissão de escrita |
| `enrollments` | Hash dos códigos de cadastro e sua expiração |
| `audit` | Ator, ação, agente, comando, detalhe e data |
| `login_attempts` | Tentativas recentes por endereço para limitar login |

SQL usa parâmetros em vez de concatenar dados do usuário. Cada requisição abre sua própria conexão. SQLite usa WAL, chaves estrangeiras e espera de até quinze segundos por bloqueios. O claim do comando é transacional, evitando que dois consumidores recebam o mesmo item.

### API

| Método e rota | Quem usa / finalidade |
|---|---|
| `GET /api/session` | Navegador: consultar sessão e obter CSRF |
| `POST /api/login`, `POST /api/logout` | Navegador: entrar/sair |
| `GET /api/agents` | Usuário: computadores permitidos e seus compartilhamentos (`id`, `label`, `mode`) |
| `GET /api/agents/<id>/shares` | Usuário com acesso ao agente: compartilhamentos autorizados |
| `POST /api/agents/<id>/commands` | Usuário: criar operação de metadados (`list_dir`, `search`, `mkdir`, `rename`, `move`, `copy`, `delete`) com `share_id` |
| `GET /api/commands/<id>` | Solicitante ou administrador: consultar resultado |
| `POST /api/agents/<id>/transfers` | Usuário: criar transferência (`direction`, `share_id`, `path`, `size`, `sha256` opcional) |
| `PUT /api/transfers/<id>/chunks/<n>` | Dono da transferência (CSRF): enviar bloco binário de upload; cabeçalho opcional `X-Chunk-SHA256` |
| `POST /api/transfers/<id>/finalize` | Dono: conferir blocos/SHA-256 e enfileirar a gravação no agente |
| `GET /api/transfers/<id>` | Dono ou administrador: estado, `bytes_done`, tamanho, erro e blocos já recebidos (`received`) |
| `POST /api/transfers/<id>/cancel` | Dono ou administrador: cancelar e apagar temporários |
| `GET /api/transfers/<id>/download` | Dono ou administrador: download binário autenticado quando `done` |
| `POST /api/enrollments` | Administrador: código de uso único |
| `GET /api/users`, `POST /api/users` | Administrador: listar/criar usuários |
| `PUT /api/agents/<id>/permissions` | Administrador: `user_id` e `level` (`read`, `write`, `none`) |
| `POST /api/agents/<id>/revoke` | Administrador: revogar agente |
| `GET /api/audit` | Administrador: últimos 200 registros |
| `POST /api/agents/register` | Agente: código de cadastro na primeira vez; UUID e Bearer token nas seguintes |
| `POST /api/agents/<id>/heartbeat` | Agente autenticado: manter presença |
| `GET /api/agents/<id>/commands/next` | Agente autenticado: receber próximo comando |
| `POST /api/commands/<id>/result` | Agente dono do comando: enviar resultado |
| `GET /api/agent/transfers/<id>/chunks/<n>` | Agente da transferência: baixar bloco de upload (com `X-Chunk-SHA256`) |
| `POST /api/agent/transfers/<id>/begin` | Agente da transferência: informar tamanho do arquivo de download |
| `PUT /api/agent/transfers/<id>/chunks/<n>` | Agente da transferência: enviar bloco de download |

A confirmação final do agente usa a rota existente `/api/commands/<id>/result` (com `size` e `sha256`), em vez de uma rota `/complete` separada: assim o mesmo mecanismo de reenvio persistente protege comandos e transferências. Códigos de erro: `400` (dados inválidos, bloco com tamanho/SHA errado), `401/403` (autenticação/permissão, compartilhamento somente leitura), `404` (id ou compartilhamento inexistente), `409` (estado incorreto, cancelada, bloco divergente), `413` (acima do limite), `429` (excesso de transferências) e `507` (cota/espaço do servidor).

Operações do navegador que alteram estado usam o cabeçalho `X-CSRF-Token`. As rotas do agente usam `Authorization: Bearer TOKEN` e não aceitam a sessão do navegador como autenticação do agente.

Exemplos de corpo para criar comandos:

```json
{"command": "list_dir", "share_id": "disco-c", "path": "Users/Public", "offset": 0, "limit": 500}
```

```json
{"command": "search", "path": "documentos", "query": "relatorio"}
```

```json
{"command": "copy", "path": "documentos/relatorio.txt", "destination": "copia.txt"}
```

```json
{"command": "delete", "path": "copia.txt", "confirmed": true}
```

Upload e download **não** passam por `/commands`: um `upload`/`download` enviado ali é recusado com `400`. Exemplo de criação de upload (somente metadados):

```http
POST /api/agents/<agent_id>/transfers
Content-Type: application/json
X-CSRF-Token: <token-da-sessao>

{"direction": "upload", "share_id": "projetos", "path": "documentos/arquivo.zip", "size": 104857600}
```

Resposta: `{"transfer_id": "<uuid>", "chunk_size": 4194304, "total_chunks": 25, "status": "receiving", "bytes_done": 0, ...}`. Em seguida, cada bloco `n` (bytes `n*4 MiB` até o fim) vai em `PUT /api/transfers/<transfer_id>/chunks/<n>` com `Content-Type: application/octet-stream`.

## 7. HTTPS

O Flask aceita certificado e chave via variáveis de ambiente. O debug fica desligado em todos os modos. Para uma demonstração local, gere um certificado de trinta dias com o IPv4 do servidor:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-opcionais.txt
.\.venv\Scripts\python.exe scripts/gerar_certificado.py --endereco 192.168.0.10
$env:REMOTE_EXPLORER_TLS_CERT=(Resolve-Path certificados/servidor.pem).Path
$env:REMOTE_EXPLORER_TLS_KEY=(Resolve-Path certificados/servidor.key).Path
.\.venv\Scripts\python.exe server/app.py
```

O certificado também inclui `localhost` e `127.0.0.1`. Repita `--endereco` para incluir outro nome/IP. Se o IP mudar, gere outro certificado em uma pasta diferente e atualize os clientes.

No computador do agente, copie **somente o certificado público `servidor.pem`**, nunca a chave `servidor.key`:

```powershell
$env:REMOTE_EXPLORER_SERVER="https://192.168.0.10:5000"
$env:REMOTE_EXPLORER_CA="C:\Certificados\servidor.pem"
python agent/agent.py
```

Cadastre o agente diretamente com o endereço HTTPS. Uma identidade já vinculada a HTTP não é enviada automaticamente para um endereço diferente: pare o agente, use um novo arquivo `REMOTE_EXPLORER_CONFIG` e um novo código de cadastro, e revogue a identidade antiga.

No navegador, acesse o endereço **https://** correspondente. Um certificado de demonstração é autoassinado e não é confiável por padrão: importe o certificado público nas autoridades confiáveis do usuário pelo gerenciador de certificados do Windows, após conferir sua origem, e remova-o ao terminar a demonstração. Para uso institucional, utilize certificado emitido por uma autoridade confiável. O agente sempre verifica o certificado e o nome/IP; o código não usa `verify=False`.

Quando TLS está configurado, o servidor utiliza cookie `Secure`, além de `HttpOnly` e `SameSite=Strict`. O servidor Flask integrado é destinado à apresentação e ao laboratório; exposição pública exige implantação apropriada com servidor WSGI, HTTPS e administração de infraestrutura.

## 8. Executável e instalador Windows

Os dois executáveis **Windows x64** (`RemoteFileExplorerAgente.exe` e `RemoteFileExplorerConsole.exe`) estão na página de [Releases](https://github.com/Natezinn/Remote_File_Explorer/releases/latest); também podem ser gerados em `dist/` com o comando abaixo. Eles incorporam o Python e as dependências do agente; o computador que apenas executa esses arquivos não precisa instalar Python. O servidor continua sendo iniciado pelo código Python.

Para gerar novamente os EXEs, em um Windows com Python e Tcl/Tk:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-opcionais.txt
powershell -ExecutionPolicy Bypass -File scripts/gerar_executavel.ps1 -Python .\.venv\Scripts\python.exe
```

O comando produz `dist/RemoteFileExplorerAgente.exe` (interface gráfica) e `dist/RemoteFileExplorerConsole.exe` (terminal). A política `Bypass` vale apenas para esse processo; não altera a configuração permanente do PowerShell. Políticas institucionais podem impedir scripts não assinados.

Copie `dist/` e `instalador/` preservando as duas pastas lado a lado. No computador de destino:

```powershell
powershell -ExecutionPolicy Bypass -File instalador/instalar.ps1
```

O instalador não precisa de administrador: copia os programas para `%LOCALAPPDATA%\Programs\RemoteFileExplorer` e cria um atalho no menu Iniciar. Abra **Remote File Explorer - Agente**, configure os compartilhamentos, o servidor e o código de cadastro. Não há início automático com o Windows nem instalação oculta de serviço.

Para remover, pare o agente e execute:

```powershell
powershell -ExecutionPolicy Bypass -File instalador/instalar.ps1 -Desinstalar
```

A configuração e a pasta compartilhada são preservadas para não perder arquivos. Revogue o agente no servidor quando ele deixar de ser utilizado. Os EXEs gerados localmente não possuem assinatura digital; a política de execução do computador pode exigir autorização. O instalador fornecido é um script PowerShell por usuário, não um pacote MSI.

## 9. Configuração por ambiente

| Variável | Padrão / uso |
|---|---|
| `REMOTE_EXPLORER_SERVER` | `http://127.0.0.1:5000`; servidor ao qual o agente se conecta |
| `REMOTE_EXPLORER_ROOT` | Compatibilidade: se definida, substitui a lista e vira o único compartilhamento `default` (leitura e escrita). Nunca habilita disco inteiro |
| `REMOTE_EXPLORER_PROTECTED` | Caminhos extras a bloquear no agente, separados por `;` |
| `REMOTE_EXPLORER_ENROLLMENT` | Código de cadastro necessário apenas no primeiro registro |
| `REMOTE_EXPLORER_CONFIG` | Caminho alternativo do JSON do agente; útil para simular dois agentes no mesmo PC |
| `REMOTE_EXPLORER_CA` | Certificado/CA confiável; ausente utiliza as autoridades padrão do requests |
| `REMOTE_EXPLORER_DATA` | Pasta do banco e chave de sessão; padrão `server/data` |
| `REMOTE_EXPLORER_TRANSFER_DIR` | Área temporária de transferências; padrão `server/data/transfers` (fora da pasta `static`) |
| `REMOTE_EXPLORER_CHUNK_SIZE` | Bloco em bytes; padrão `4194304` (4 MiB), entre 64 KiB e 8 MiB |
| `REMOTE_EXPLORER_MAX_TRANSFER_SIZE` | Limite por arquivo; padrão `1073741824` (1 GiB), entre 1 MiB e 64 GiB |
| `REMOTE_EXPLORER_TRANSFER_QUOTA` | Soma máxima de transferências na área temporária; padrão 4 GiB |
| `REMOTE_EXPLORER_TRANSFER_MIN_FREE` | Espaço livre mínimo a preservar no disco do servidor; padrão 256 MiB |
| `REMOTE_EXPLORER_TRANSFERS_PER_USER` / `_PER_AGENT` | Transferências ativas simultâneas; padrão 3 por usuário e 6 por agente |
| `REMOTE_EXPLORER_TRANSFER_IDLE` | Segundos sem bloco novo até expirar um upload parado; padrão 900 |
| `REMOTE_EXPLORER_COMMAND_IDLE` | Segundos sem progresso até expirar um comando em processamento; padrão 300 |
| `REMOTE_EXPLORER_TRANSFER_MAX_DURATION` | Duração máxima de qualquer transferência; padrão 6 h |
| `REMOTE_EXPLORER_TRANSFER_RETENTION` | Tempo que um download pronto fica disponível; padrão 3600 s |
| `REMOTE_EXPLORER_HOST` | Endereço de escuta; padrão `0.0.0.0`; use `127.0.0.1` para limitar ao próprio PC |
| `REMOTE_EXPLORER_PORT` | Porta do servidor; padrão `5000` |
| `REMOTE_EXPLORER_TLS_CERT` | Caminho do certificado PEM do servidor |
| `REMOTE_EXPLORER_TLS_KEY` | Caminho da chave privada correspondente |
| `REMOTE_EXPLORER_ADMIN` | Nome do administrador para inicialização não interativa |

As variáveis de ambiente configuradas com `$env:` valem para o terminal atual e seus processos filhos. Nas próximas sessões, configure novamente as opções do agente de console ou utilize a interface gráfica, que salva os campos. UUID e token são persistidos nos dois modos.

## 10. Segurança, limites e recuperação

### Isolamento da pasta

`normalizar_caminho()` bloqueia `..`, caminhos absolutos, UNC, letras de unidade, nomes reservados do Windows e streams alternativos como `arquivo:segredo`. `caminho_seguro()` resolve o destino e verifica se permanece dentro da raiz.

Links simbólicos, junções/reparse points e arquivos com hard links são rejeitados (aparecem com 🔒 na listagem). Uma raiz de disco (`C:\`) ou a pasta pessoal inteira só é aceita com `allow_volume_root: true`, gravado pela confirmação local, e **sempre em modo `read`**. A API trabalha somente com `share_id` + caminho relativo; um `share_id` inventado é recusado pelo servidor (`404`) e pelo agente. Operações que modificam a própria raiz são proibidas. Cópia e exclusão de pastas fazem uma inspeção prévia da árvore.

### Credenciais protegidas mesmo com o disco inteiro

O agente bloqueia leitura, listagem, pesquisa e escrita (por caminho canônico, sem diferenciar maiúsculas) de:

- seu próprio `agent_config.json`, `.lock`, `.tmp`, o certificado/CA configurado e a pasta `%LOCALAPPDATA%\RemoteFileExplorer`;
- dados do servidor no mesmo computador (`server/data`, `REMOTE_EXPLORER_DATA`, `REMOTE_EXPLORER_TRANSFER_DIR`);
- `.ssh`, `.aws`, `.azure`, `.gnupg`, `.docker`, `.kube`, `gcloud`, `gh`, Credenciais/Protect/Crypto/Vault do Windows, perfis do Chrome/Edge/Brave/Firefox/Opera e `Windows\System32\config`;
- em compartilhamentos de disco/pasta pessoal, também arquivos como `*.pem`, `*.key`, `*.pfx`, `*.p12`, `*.kdbx`, `id_rsa*`, `.env`, `.git-credentials`, `.netrc` e `NTUSER.DAT`.

Esses itens nem aparecem na listagem. A antiga regra “a configuração deve ficar fora da pasta compartilhada” foi substituída por esse bloqueio explícito, que vale para qualquer compartilhamento. Um compartilhamento cuja raiz fica dentro de uma dessas áreas é recusado.

Essas verificações não substituem as permissões do sistema operacional: o processo do agente deve rodar como usuário comum, e a pasta compartilhada não deve ser alterada por um processo local hostil. Existe uma janela entre validar um caminho e utilizá-lo, e este projeto acadêmico não implementa um sandbox do kernel contra ataques locais concorrentes. A pasta do servidor, os tokens e os certificados devem permanecer fora da pasta compartilhada.

### Autenticação e dados

**Login sem senha:** usuários (inclusive o administrador) entram digitando apenas o nome. Isso facilita a demonstração, mas significa que **qualquer pessoa que alcance o servidor e saiba um nome de usuário tem o acesso dele** — inclusive aos compartilhamentos de disco inteiro. Use somente em rede local controlada (ou Tailscale), com `REMOTE_EXPLORER_HOST=127.0.0.1` quando não precisar de acesso por outros PCs, e nunca exponha a porta na internet. Os agentes continuam autenticados por token próprio. Tokens possuem aleatoriedade criptográfica e somente seus hashes SHA-256 são guardados no servidor. Há limite de cinco tentativas de login por endereço em sessenta segundos, o que dificulta adivinhar nomes de usuário. Usuários atrás do mesmo NAT compartilham esse limite.

O agente precisa manter seu token recuperável no JSON local. `chmod` restringe permissões em sistemas compatíveis; no Windows, a proteção efetiva depende das ACLs da conta e da pasta. Proteja também `server/data`: o banco guarda metadados, e `server/data/transfers` guarda temporariamente os arquivos em trânsito (apagados ao concluir o upload, ao cancelar, ao expirar ou após o período de retenção do download). O banco não é criptografado em repouso.

Auditoria não armazena tokens ou conteúdo dos arquivos. Ela registra solicitações e seus resultados, mas não é imutável contra o administrador do próprio computador. Os últimos 200 eventos aparecem na interface; os registros completos permanecem no SQLite.

### Limites deliberados

- Upload/download: **1 GiB por arquivo** (configurável), em blocos de **4 MiB**; cada requisição HTTP continua limitada a 12 MiB. `MAX_TRANSFER_SIZE` é aceito; `MAX_TRANSFER_SIZE + 1` é recusado antes de alocar armazenamento.
- Transferências ativas: 3 por usuário, 6 por agente; cota temporária de 4 GiB e espaço mínimo livre no servidor.
- Fila: até **20 comandos ativos por agente**.
- Uma operação por vez em cada agente; agentes diferentes podem trabalhar simultaneamente.
- Listagem: páginas de **500 itens** (máx. 1.000), ordenação estável (pastas primeiro, nome); até **100.000 entradas** examinadas por pasta.
- Pesquisa: até **10.000 entradas examinadas**, **500 resultados** ou **30 segundos**; a tela informa truncamento.
- Cópia/movimentação/exclusão: inspeção de até **10.000 itens**, **1 GiB** e **60 segundos**. A fase efetiva de cópia/exclusão depende do disco e não tem cancelamento forçado.
- Comando pendente expira após **120 segundos** sem progresso do agente; em processamento, após **300 segundos sem atividade**. Cada bloco transferido renova o prazo; a duração máxima é de 6 horas.
- Resultados concluídos são removidos após **24 horas**, na próxima atividade da fila/listagem/consulta. Não há thread de limpeza quando o servidor está ocioso.
- Sessão de usuário: até oito horas, renovada conforme o comportamento padrão de sessão permanente do Flask.

A versão anterior usava Base64 integral dentro do JSON, o que limitava os arquivos a 8 MiB e os mantinha na memória e no SQLite. Agora cada processo mantém no máximo um bloco (4 MiB) na memória; o teste automatizado mede o pico durante um download de 24 MiB. A área temporária usa um arquivo por transferência com travas por processo, então o servidor deve rodar como **um único processo** (como o servidor Flask integrado). O projeto continua não sendo um sistema de backup de volumes. Cópia não preserva necessariamente ACLs, proprietário ou todos os metadados do arquivo original.

### Falhas e reconexão

Requisições JSON do agente têm timeout de conexão de cinco segundos e de leitura de quinze segundos; cada bloco tem 120 segundos e até cinco tentativas com espera exponencial limitada (falhas de rede, `429` e `5xx`). Reenviar um bloco é seguro: o servidor compara o SHA-256 e responde `409` se o conteúdo divergir. Se o servidor cair, o agente avisa e tenta novamente; não encerra apenas por indisponibilidade de rede.

Se perder a conexão depois de executar, o agente guarda a resposta e tenta enviá-la novamente. O servidor não sobrescreve um resultado já finalizado. Se o processo for interrompido com uma operação marcada, mas ainda sem resposta salva, o agente informa estado incerto na próxima execução e **não repete a operação automaticamente**.

A transação SQLite e o registro local não tornam a operação de disco e a resposta HTTP uma única transação distribuída. Se houver interrupção durante uma cópia, disco cheio ou timeout, podem existir arquivos parciais. Confira a pasta antes de repetir. Timeout no servidor não cancela uma operação de disco já iniciada.

Uploads nunca deixam arquivo final incompleto: o agente grava `.<nome>.<id>.part` na pasta de destino e só renomeia (sem sobrescrever) depois de conferir tamanho e SHA-256. Em erro ou cancelamento o parcial é apagado; se o agente cair no meio, o caminho do parcial fica registrado e é apagado na próxima inicialização, e o comando é encerrado como “interrompido” — a gravação não é repetida. Se o arquivo de origem mudar durante um download, o agente interrompe e informa conflito.

Se a resposta do primeiro cadastro for perdida antes de salvar o token, pode restar um registro órfão. Revogue esse registro no painel e gere outro código. Se o banco for apagado, identidades antigas não são recuperáveis: cadastre novamente com outro arquivo de configuração. Uma única instância pode usar o mesmo JSON de agente por vez.

### Fora do escopo da versão acadêmica

Terminal/shell remoto, execução de programas, escrita na raiz do disco, elevação de privilégio, webcam, teclado, registro do Windows e controle de área de trabalho permanecem ausentes. Também não há substituição de arquivos existentes, retomada de download parcial no agente, lixeira, senha, MFA, instalador MSI assinado ou serviço automático do Windows.

## 11. Relação com Sistemas Operacionais

| Conceito | Onde aparece |
|---|---|
| Sistemas de arquivos e diretórios | `pathlib`, listagem, metadados, hierarquia e operações de arquivos |
| Caminhos e resolução de nomes | Raiz compartilhada, caminhos relativos, normalização e resolução segura |
| Entrada e saída | Leitura/escrita binária, cópia, criação de pastas e persistência no SQLite |
| Processos | Navegador, servidor e agente são processos independentes |
| Comunicação entre processos | Mensagens HTTP/JSON entre processos no mesmo computador ou em computadores distintos |
| Rede e cliente-servidor | TCP/IP, endereço IPv4, porta, polling, timeouts e HTTPS |
| Permissões | ACLs do Windows, usuário que executa o agente e permissões da aplicação |
| Concorrência | Heartbeat em thread, fila, transação de claim e exclusão de instâncias duplicadas |
| Gerenciamento de recursos | Limites de tamanho, fila e pesquisa, encerramento de conexões e arquivos com `with` |
| Segurança | Autenticação, tokens, CSRF, bloqueio de traversal, TLS e auditoria |
| Recuperação de falhas | Registro persistente de resultados e tratamento de estados incertos |

A fila em SQLite é uma fila de tarefas da aplicação, não o escalonador de processos do sistema operacional. O banco participa da coordenação, enquanto o SO continua responsável por threads, memória, sockets, locks e acesso ao disco.

## 12. Testes e roteiro para apresentação

Com as dependências principais instaladas, execute na raiz do projeto:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Os testes usam pastas temporárias e banco separado; nada é gravado em `C:\` (o teste de raiz de volume apenas lista a unidade e confere que `documentos/` e `exemplo.txt` não foram criados). Para incluir as transferências de 64 MiB e 100 MiB:

```powershell
$env:REMOTE_EXPLORER_TESTES_GRANDES="1"; .\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

 Um teste abre um servidor HTTP somente em `127.0.0.1` com porta livre para exercitar o agente real. O teste de symlink é ignorado quando o Windows não permite criá-lo; isso é explicitamente indicado na saída.

Roteiro de apresentação:

1. Mostre a arquitetura e inicie o servidor sem agentes.
2. Faça login, gere um código e inicie o agente.
3. Mostre o UUID persistente e o estado ONLINE.
4. Na janela do agente, use **Compartilhar disco inteiro (somente leitura)…** com `C:` e confirme; adicione `C:\Compartilhado` como leitura e escrita.
5. No site, escolha `Disco local (C:)`, navegue em `Users` e mostre que pastas protegidas aparecem com 🔒 / “Acesso negado pelo Windows” e que não há botões de escrita.
6. Escolha `Compartilhado`, envie um arquivo de 20 a 100 MiB e mostre o progresso e os `PUT .../chunks/<n>` em **F12 → Network** (corpo binário, não Base64).
7. Baixe o arquivo e compare tamanho e hash (`Get-FileHash arquivo -Algorithm SHA256`). Explique: antes eram 8 MiB em Base64; agora são blocos binários de 4 MiB.
8. Explique que `C:\` é lido pelo agente local e que `C$` (compartilhamento administrativo SMB) não é usado.
9. Pesquise, renomeie, copie e mova o arquivo; confirme uma exclusão.
10. Crie um usuário com leitura e mostre que não possui ações de escrita.
11. Consulte a auditoria e relacione cada operação ao comando executado.
12. Encerre o agente e aguarde o estado OFFLINE.
13. Explique a fila, o bloqueio de traversal e o comportamento em falhas.

## 13. Referências técnicas

- [Flask: segurança de aplicações web](https://flask.palletsprojects.com/en/stable/web-security/) — limites de requisições, cookies e proteção CSRF.
- [Requests: uso avançado](https://requests.readthedocs.io/en/stable/user/advanced/) — verificação de certificados e timeouts.
- [PyInstaller: opções de empacotamento](https://www.pyinstaller.org/en/stable/usage.html) — geração de executável em arquivo único e modo gráfico.
