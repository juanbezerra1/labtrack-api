# labtrack-api

[![CI](https://github.com/juanbezerra1/labtrack-api/actions/workflows/ci.yml/badge.svg)](https://github.com/juanbezerra1/labtrack-api/actions/workflows/ci.yml)

**Uma API REST sobre um esquema PostgreSQL: o banco recusa dado ruim e a API explica o motivo.**

Ela é construída sobre o [labtrack-db](https://github.com/juanbezerra1/labtrack-db), o esquema de um laboratório de
biossinais inventado (estudos, participantes, sessões, gravações, tentativas e os equipamentos que as fizeram) que eu
escrevi antes; toda linha que ela serve é sintética. FastAPI e psycopg 3, SQL escrito à mão, sem ORM. O ponto não é o
CRUD, e sim as bordas: uma restrição do PostgreSQL virando `409 room-already-booked`, dois papéis de banco, transações
visíveis no código, uma corrida entre duas requisições testada sem depender de sorte, e uma suíte de testes que roda
contra um PostgreSQL de verdade e que eu já vi falhar de propósito.

English: [README.md](README.md)

O que a API responde quando uma reserva se sobrepõe a outra na mesma sala: o PostgreSQL recusa a linha e a
API transforma o nome da restrição neste documento (mais respostas
[mais abaixo](#quando-o-banco-diz-não)):

```json
{
  "type": "urn:labtrack-api:problem:room-already-booked",
  "title": "The room is already booked at that time",
  "status": 409,
  "detail": "Key (room, during)=(R05, [\"2026-12-04 12:30:00+00\",\"2026-12-04 14:00:00+00\")) conflicts with existing key (room, during)=(R05, [\"2026-12-04 12:00:00+00\",\"2026-12-04 13:30:00+00\")).",
  "instance": "/sessions",
  "constraint": "session_room_no_overlap"
}
```

## Visão geral

| | |
|---|---:|
| Endpoints | 23 |
| Desses, endpoints que alteram dados | 8 |
| Restrições do banco com resposta própria | 18 |
| Tipos de problema, cada um com status e título | 53 |
| Verificações de qualidade do labtrack-db que ficam em zero | 12 |
| Defeitos plantados de propósito nos testes, todos percebidos | 17 |

Se você tem só cinco minutos, leia nesta ordem: o [tour guiado](#o-tour-guiado), as três respostas em
[quando o banco diz não](#quando-o-banco-diz-não),
[`docs/design-notes.md`](docs/design-notes.md) (em inglês: por que ela é assim, e doze armadilhas em que eu caí) e
[`tests/test_writes_sessions.py`](tests/test_writes_sessions.py), onde a corrida entre duas requisições é testada.

```mermaid
flowchart LR
    C["client"] --> K["API key"]
    K --> M["request models"]
    M --> R["route rules"]
    R --> P[("PostgreSQL: constraints and triggers")]
    P --> T["constraint name to problem type"]
    K -.-> E["application/problem+json"]
    M -.-> E
    R -.-> E
    T --> E
```

## Início rápido

Você precisa do Docker e do repositório [labtrack-db](https://github.com/juanbezerra1/labtrack-db) ao lado deste: o esquema
e os dados vêm de lá.

```bash
git clone https://github.com/juanbezerra1/labtrack-db.git
git clone https://github.com/juanbezerra1/labtrack-api.git
cd labtrack-api
docker compose up --build -d
docker compose ps
```

Espere até o `api` aparecer como `healthy` (`docker compose logs setup` mostra o que a etapa do esquema e dos dados
fez). Depois pergunte alguma coisa com a chave de demonstração (ela é pública, está no
[`docker-compose.yml`](docker-compose.yml): não exponha a porta de um computador que importa):

```bash
curl -H "X-API-Key: demo-key-change-me-0000" http://localhost:8000/studies
```

Depois abra <http://localhost:8000/docs>, aperte **Authorize** e cole a chave: todas as rotas podem ser testadas dali.
`docker compose down -v` para tudo e apaga o banco.

O que muda na sua máquina:

* **Windows PowerShell:** lá, `curl` é um apelido de outro comando. Escreva `curl.exe -H "X-API-Key:
  demo-key-change-me-0000" http://localhost:8000/studies`, ou use a página `/docs`.
* **A porta 8000 está ocupada.** Suba com `LABTRACK_API_PORT=8001 docker compose up --build -d` (PowerShell:
  `$env:LABTRACK_API_PORT = "8001"; docker compose up --build -d`).
* **Sem Docker.** Você precisa de um PostgreSQL 16 onde possa criar um banco, de Python 3.10 ou mais novo e do
  labtrack-db clonado ao lado deste repositório:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ../labtrack-db -e .
export LABTRACK_DSN=postgresql://USER:PASSWORD@localhost:5432/labtrack
labtrack createdb && labtrack migrate && labtrack seed --scale small
python -c "import secrets; print(secrets.token_urlsafe(24))"
export LABTRACK_API_KEYS=me:write:PASTE-THE-KEY-IT-PRINTED
labtrack-api
```

No Windows, escreva `py -m venv .venv`, ative com `.venv\Scripts\Activate.ps1`, instale com `py -m pip install -e
../labtrack-db -e .`, defina as variáveis como `$env:LABTRACK_DSN = "..."` e suba o servidor com `py -m labtrack_api`.
Se o PowerShell não deixar ativar o ambiente ("a execução de scripts foi desabilitada neste sistema"), rode uma vez
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` e abra uma janela nova.

## O tour guiado

O [`scripts/tour.py`](scripts/tour.py) usa só a biblioteca padrão, então roda antes de você instalar qualquer coisa.
Ele cadastra dois participantes, agenda uma sessão, é recusado de propósito (a sala está ocupada), conclui a sessão
entregando uma gravação, guarda tentativas, é recusado de novo de propósito (uma tentativa que termina depois da
gravação) e lê tudo de volta. Ele **escreve** no banco, então rode contra o que o início rápido criou. A chave vem de
`--key` ou da variável `LABTRACK_API_KEY` e precisa ser uma chave de escrita.

```bash
python3 scripts/tour.py --url http://localhost:8000 --key demo-key-change-me-0000
```

No Windows: `py scripts/tour.py --url http://localhost:8000 --key demo-key-change-me-0000`. Isto foi o que ele imprimiu
num banco novo (`labtrack_demo` é o nome do banco onde eu rodei, as datas são as do dia, porque o tour agenda para
daqui a uma semana, e os números da sessão e da gravação dependem do que o banco já tem):

```console
$ python3 scripts/tour.py --url http://localhost:8000 --key demo-key-change-me-0000
 1. GET   /health                                200  ok, database labtrack_demo
 2. GET   /studies                               200  3 studies; the tour uses EMG-03
 3. POST  /participants                          201  registered P9001
 4. POST  /studies/EMG-03/enrollments            201  P9001 joined EMG-03
 5. POST  /participants                          201  registered P9002
 6. POST  /studies/EMG-03/enrollments            201  P9002 joined EMG-03
 7. GET   /researchers /devices /sessions        200  Hugo Ferraz, SN-EMG-01, room R05
 8. POST  /sessions                              201  session 262: P9001, R05, 2026-12-04 09:00-10:30
 9. POST  /sessions                              409  room-already-booked (on purpose)
      The room is already booked at that time; constraint session_room_no_overlap
10. POST  /sessions/262/complete                 200  status completed, recording 461
11. POST  /recordings/461/trials                 201  3 trials, 4 values
12. POST  /recordings/461/trials                 422  trial-beyond-recording (on purpose)
      Trial 4 ends after 60.00 s, the duration of the recording.
13. GET   /recordings/461/trials                 200  3 trials, 4 values
14. PATCH /recordings/461                        200  qc passed; 2 of 3 trials valid (66.7 %)

The tour is over: 18 requests, nothing unexpected.
```

Cada execução cadastra dois participantes novos (`P9001` e `P9002`, ou os próximos códigos livres), então você pode
rodar de novo. O tour termina com código 1 se a API responder algo que ele não esperava.

## Quando o banco diz não

As regras do laboratório moram no banco, então a API não as copia: ela deixa o PostgreSQL recusar a linha, lê o *nome da
restrição* que disse não e o transforma num status e numa frase. Três respostas, de três lugares diferentes. Reservar a
sala R05 das 09:30 às 11:00 quando outra sessão a ocupa das 09:00 às 10:30 é recusado por uma **restrição de exclusão**
(os horários na frase estão em UTC; o laboratório está em UTC-3):

```json
{
  "type": "urn:labtrack-api:problem:room-already-booked",
  "title": "The room is already booked at that time",
  "status": 409,
  "detail": "Key (room, during)=(R05, [\"2026-12-04 12:30:00+00\",\"2026-12-04 14:00:00+00\")) conflicts with existing key (room, during)=(R05, [\"2026-12-04 12:00:00+00\",\"2026-12-04 13:30:00+00\")).",
  "instance": "/sessions",
  "constraint": "session_room_no_overlap"
}
```

Uma sessão antes de o participante assinar o consentimento é recusada por um **gatilho** do labtrack-db, que escreve a
própria frase:

```json
{
  "type": "urn:labtrack-api:problem:session-before-consent",
  "title": "The session is before the consent date",
  "status": 422,
  "detail": "session on 2026-10-20 is before the participant signed consent (2026-10-28)",
  "instance": "/sessions",
  "constraint": "session_before_consent"
}
```

Uma tentativa que termina depois da gravação é recusada pela **rota**: um `CHECK` não enxerga outra tabela, e o
labtrack-db não tem gatilho para esta regra (a verificação `trial_beyond_recording` acha essas linhas depois), então a
rota guarda a regra antes de gravar os dados, e nada do lote é gravado:

```json
{
  "type": "urn:labtrack-api:problem:trial-beyond-recording",
  "title": "A trial ends after its recording does",
  "status": 422,
  "detail": "Trial 4 ends after 60.00 s, the duration of the recording.",
  "instance": "/recordings/461/trials"
}
```

Todos os erros têm esta forma ([RFC 9457](https://www.rfc-editor.org/rfc/rfc9457.html)): uma chave que falta, um corpo
malformado, uma consulta que demora demais e também um defeito do próprio código (esse não revela nada do servidor). Os
53 tipos estão em [`docs/endpoints.md`](docs/endpoints.md) (em inglês), junto das 23 rotas e de exemplos do que enviar.

## As doze verificações ficam em zero

O labtrack-db tem doze verificações de qualidade dos dados, cada uma contando as linhas que quebram uma regra do
laboratório: o `labtrack check` precisa dizer zero em todas. Quem escreve neste banco é a API, então ela precisa cumprir
essa promessa, e cada regra tem um responsável:

| Verificação do labtrack-db | Quem a mantém em zero | A resposta a uma requisição que a quebraria |
|---|---|---|
| `room_double_booked` | a restrição de exclusão `session_room_no_overlap` | `409 room-already-booked` |
| `visits_out_of_order` | a rota, sob um bloqueio na linha do participante | `422 visit-out-of-order` |
| `completed_without_recording` | uma única requisição grava as gravações e muda o status | `422 validation-error` |
| `recording_outside_session` | a rota, sobre a janela semiaberta da sessão | `422 recording-outside-session` |
| `recording_of_uncompleted_session` | a rota | `409 session-not-completed` |
| `trial_beyond_recording` | a rota, sobre os valores como serão gravados | `422 trial-beyond-recording` |
| `feature_for_missing_channel` | a rota | `422 unknown-channel` |
| `feature_of_wrong_modality` | a rota | `422 unknown-feature` |
| `channel_count_mismatch` | ninguém precisa: `n_channels` é o tamanho de `channels` | (não dá para enviar errado) |
| `session_after_withdrawal` | um gatilho do labtrack-db | `422 session-after-withdrawal` |
| `device_used_after_retirement` | a rota | `422 device-retired` |
| `researcher_not_employed` | a rota | `422 researcher-not-employed` |

O [`tests/test_invariants.py`](tests/test_invariants.py) prova isso pelo caminho inverso: envia centenas de requisições
aleatórias (com semente fixa), boas e ruins, e então pede ao banco que rode as doze verificações.

## Como ela é feita

* **FastAPI e psycopg 3, SQL escrito à mão.** Um valor nunca vira parte do texto do SQL. O esquema pertence ao
  labtrack-db, e a API confere, ao subir, que toda coluna que ela usa existe, e diz o que falta se não existir.
* **Dois pools de conexões, dois papéis.** As leituras rodam como `labtrack_reader` em transações somente de leitura; as
  escritas rodam como `labtrack_writer`, que não pode mudar o esquema. Os papéis vêm da migração 0007 do labtrack-db.
* **Transações à vista.** As conexões ficam em modo autocommit; uma unidade de trabalho diz `with db.transaction():`
  no ponto onde acontece.
* **Paginação por chave** (keyset), não `OFFSET`: entra o `next_cursor`, sai a próxima página, nenhuma linha duas vezes e
  nenhuma pulada.
* **Chaves de API** com dois escopos (leitura e escrita), comparadas como resumos SHA-256 em tempo constante.
* **Documentos de problema** para todo erro, montados a partir da restrição que recusou os dados.

Os motivos, e o que deu errado no caminho, estão em [`docs/design-notes.md`](docs/design-notes.md) (em inglês).

## Configuração

Lida uma vez, quando o servidor sobe. Um valor errado o impede de subir, com uma mensagem que diz qual variável e o que
fazer.

| Variável | O que faz | Padrão |
|---|---|---|
| `LABTRACK_DSN` | String de conexão do PostgreSQL (a mesma variável que o comando `labtrack` usa) | `postgresql://labtrack:labtrack@localhost:5432/labtrack` |
| `LABTRACK_API_KEYS` | As chaves, como `nome:escopo:chave` separadas por vírgula. O escopo é `read` ou `write`; uma chave tem pelo menos 16 caracteres | nenhum: o servidor não sobe |
| `LABTRACK_API_AUTH` | `on`, ou `off` para deixar todo mundo fazer tudo (só para o seu próprio computador) | `on` |
| `LABTRACK_API_READ_ROLE` | Papel do banco para o qual o pool de leitura troca; vazio roda como o usuário do login | `labtrack_reader` |
| `LABTRACK_API_WRITE_ROLE` | Papel do banco para o qual o pool de escrita troca; vazio roda como o usuário do login | `labtrack_writer` |
| `LABTRACK_API_POOL_MAX` | Máximo de conexões que cada um dos dois pools abre | `8` |

`labtrack-api --host 0.0.0.0 --port 8000` escolhe o endereço (o padrão é `127.0.0.1:8000`). O servidor fala só HTTP:
ponha-o atrás de HTTPS antes de uma chave atravessar uma rede.

## Testes e CI

```bash
python -m pip install -e ../labtrack-db -e ".[dev]"
export LABTRACK_TEST_DSN=postgresql://postgres:postgres@localhost:5432/postgres
pytest
```

No Windows: `py -m pip install -e ../labtrack-db -e ".[dev]"` e `$env:LABTRACK_TEST_DSN = "..."`. O usuário da string de
conexão precisa poder criar bancos. Os testes criam os seus, com nomes aleatórios, a partir de um modelo (template) que
guarda os dados do labtrack-db, e os apagam no fim; nada do que você tem é tocado. Sem `LABTRACK_TEST_DSN`, os testes que
precisam de servidor são pulados, e os que não precisam continuam rodando.

Eles cobrem cada rota contra o que o SQL puro diz; as escritas e o que o banco recusa; duas requisições no mesmo
instante (tornadas determinísticas com um gatilho que dorme, não com sorte); as doze verificações depois de tráfego
aleatório; os dois papéis e o que cada um não pode fazer; toda resposta de erro; um servidor que fecha as conexões; as
chaves e as configurações; e esta documentação: os números acima, a tabela de rotas, a tabela de tipos de problema, as
variáveis de ambiente, as três respostas mostradas aqui, cada link e cada caminho, e que os dois READMEs têm os mesmos
comandos e as mesmas saídas. O tour guiado roda contra um servidor de verdade e a saída dele é comparada com a impressa
acima; o pacote (wheel) é construído e aberto.

`python scripts/mutation_check.py` vai um passo além: copia o projeto, quebra-o de 17 jeitos plausíveis (o bloqueio de
linha esquecido, um papel que não troca, uma chave que sempre é aceita...) e confere que os testes percebem cada um. A
última execução pegou 17 de 17 em cerca de dois minutos e meio.

O [`.github/workflows/ci.yml`](.github/workflows/ci.yml) roda `ruff`, `mypy` (estrito) e `pytest` contra um serviço
`postgres:16` em Python 3.10, 3.13 e 3.14, e um segundo job constrói as imagens com `docker compose`, espera o `/health` e
pede `/studies` com e sem chave.

## Estrutura do repositório

| Caminho | O que tem |
|---|---|
| `src/labtrack_api/` | O pacote: `app.py`, `auth.py`, `db.py`, `errors.py`, `models.py`, `pagination.py`, `settings.py` e um módulo por recurso em `routes/` |
| `tests/` | A suíte de testes; o `helpers.py` monta um mundo pequeno só dele numa cópia privada do banco |
| `docs/endpoints.md` | As rotas, como uma requisição é julgada, o que enviar, cada tipo de problema (em inglês) |
| `docs/design-notes.md` | As decisões, doze armadilhas e o que mudaria para um laboratório maior (em inglês) |
| `scripts/tour.py` | O tour guiado (só biblioteca padrão) |
| `scripts/mutation_check.py` | Quebra o código de 17 jeitos e confere que os testes percebem |
| `scripts/endpoints_table.py` | Imprime a tabela de rotas para a documentação, a partir do código |
| `scripts/problems_table.py` | Imprime a tabela de tipos de problema para a documentação, a partir do código |
| `scripts/compose-setup.sh` | O que o serviço `setup` do compose executa: esquema e dados |
| `docker-compose.yml` | PostgreSQL 16, o esquema e os dados, e esta API |
| `Dockerfile` | Só a API, como usuário sem privilégios, com verificação de saúde |

## Limites

* Os dados são sintéticos e os números também. Nada aqui é resultado.
* **O que rodou onde.** Escrevi isto num lugar sem daemon do Docker. O arquivo do compose passou no `docker compose
  config` e os passos do script de preparação foram executados à mão contra um PostgreSQL, mas eu mesmo nunca construí as
  imagens. O fluxo `ci.yml` rodou no GitHub pela primeira vez em 27 de novembro de 2026, no primeiro commit, e a execução
  está verde, o job `docker` (a imagem constrói e a pilha responde) inclusive. Só rodei os testes no Linux, nunca no
  Windows.
* O CI testa a API contra a branch `main` do labtrack-db, não contra uma versão fixa: uma mudança lá pode deixar este
  repositório vermelho.
* Nem toda tabela tem rotas de escrita. Participantes, inscrições, sessões, gravações e tentativas têm; pesquisadores,
  equipamentos e calibrações são só de leitura, e um participante não pode desistir pela API.
* As chaves não são um sistema de usuários: sem expiração, sem registro de quem fez o quê, sem limite de requisições. Os
  dois papéis são um mesmo login que troca com `SET ROLE`, o que protege contra um defeito numa rota, e não contra quem
  consegue rodar o próprio SQL.
* O relatório `/reports/monthly-throughput` lê uma view materializada que a API não consegue atualizar, então ele pode
  estar mais velho que os dados.
* As rotas `POST` não têm chave de idempotência: um cliente que estoura o tempo e manda a mesma requisição de novo pode
  receber um 409 pelo que a primeira criou.
* O [`docs/design-notes.md`](docs/design-notes.md) termina com o que mudaria em escala maior. Nada disso está feito.

## Licença

MIT, veja a [`LICENSE`](LICENSE).
