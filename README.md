# SPOOK Server (Arch Linux)

Servidor Flask + Socket.IO que roda no notebook Arch. Funções:

1. **Bridge IA** — executa tool-calls vindos do relay (scans nmap/nikto/gobuster, comandos sistema, info)
2. **Comandos/Métricas/Terminal** — socket namespace padrão para o app/overlay
3. **Overlay GTK4** — GUI Wayland (status, chat, pad, IA, notificações do celular)
4. **Relatórios** — gera `.docx` (OOXML manual) com tema do terminal, armazenados localmente e replicados via Tailscale rsync para o Hub (Umbrel/Oracle)
5. **Pareamento** — Ed25519 + token de sessão compartilhado com relay/app

## Componentes

| Arquivo | Descrição |
|---------|-----------|
| `servidor.py` | Flask + Socket.IO principal (porta 5000, acessível pelo tailnet) |
| `spook-overlay.py` | GTK4/Wayland overlay (systemd user `spook-overlay.service`) |
| `hub_store.py` | Armazenamento local-first (chat, tasks, media, finance, pad, relatorios, livros, horas, localizacao) |
| `hub_router.py` | Failover/auto-return entre Hub primário (Umbrel) e reserva (Oracle) com exponential backoff |
| `spook_pad.py` | Lógica do PAD (notas + tasks cross-device, merge 3 vias, calendário) |
| `agent/` | Agente ReAct local (Ollama) com ferramentas pentest, memória Chroma |
| `pareamento.py` | Crypto Ed25519, token de sessão |
| `relatorio_doc.py` | Gera `.docx` (OOXML zip) com cores/fonte do terminal |

## Requisitos

- Python 3.14+ (Arch)
- Tailscale ativo (para conectar aos Hubs: Umbrel 192.0.2.10:5000, Oracle 192.0.2.11:5000)
- `ydotoold` rodando (`/tmp/.ydotool_socket`) para input sintético
- Ollama (opcional, para agente local): `ollama serve` + `ollama pull qwen2.5-coder:7b`

## Variáveis de ambiente

```bash
# .env (opcional, para sobrescrever defaults)
SPOOK_DADOS=/tmp
SPOOK_CHAT_DIR=spook_chat_local
SPOOK_TASKS_DIR=spook_tasks_local
SPOOK_MEDIA_DIR=/tmp/spook_media_local
SPOOK_RELATORIOS_DIR=/home/SEU_USUARIO/spook-server/relatorios
SPOOK_CORS_ORIGINS=http://127.0.0.1:5000,http://IP_DO_TAILNET:5000
SPOOK_ORIGEM=arch
```

## Como rodar

```bash
cd ~/pentestlink-servidor
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Teste rápido
python servidor.py
# Health: curl http://IP_DO_TAILNET:5000/status  →  {"status":"online"}
```

## Testes

Os testes cobrem o **contrato JSON** entre o `hub_store.py` e o app Android
(`PentestLink`). O app lê `from`, `ts` em ms e `arquivo` no topo (chat),
`criado_por`/`due_date`/`ts` em ms (tasks) e `nome`/`bytes`/`iso`/`documentos`
(relatórios). Se um desses nomes ou unidades mudar, o teste quebra aqui em vez
de a mensagem sumir no celular sem erro.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q tests
```

As fixtures usadas pelo teste Kotlin (`DialetoTest` no repo
`spook-server-android`) são geradas a partir da saída real deste módulo:

```bash
# ajuste o caminho para o seu clone do repo Kotlin (spook-server-android)
.venv/bin/python tests/gerar_fixtures_dialeto.py \
  --out ../spook-server-android/core/src/test/resources/dialeto
```

O CI (`.github/workflows/ci.yml`) roda o pytest e compila todos os `.py` a
cada push e pull request.

## Systemd (produção)

```ini
# ~/.config/systemd/user/pentestlink.service
[Unit]
Description=SPOOK Server (Flask + Socket.IO)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=/home/SEU_USUARIO/spook-server
Environment=PYTHONUNBUFFERED=1
Environment=XDG_RUNTIME_DIR=/run/user/1000
ExecStart=/home/SEU_USUARIO/spook-server/.venv/bin/python servidor.py
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now pentestlink.service
# Logs: journalctl --user -u pentestlink.service -f
```

```ini
# ~/.config/systemd/user/spook-overlay.service
[Unit]
Description=SPOOK Overlay (GTK4 Wayland)
After=graphical-session.target
Requires=graphical-session.target

[Service]
Type=simple
Environment=GDK_BACKEND=wayland
Environment=PYTHONUNBUFFERED=1
Environment=XDG_RUNTIME_DIR=/run/user/1000
ExecStart=/usr/bin/python3 /home/SEU_USUARIO/.local/bin/spook-overlay
Restart=on-failure
RestartSec=10
TimeoutStopSec=5

[Install]
WantedBy=graphical-session.target
```

```bash
# Só inicia em sessão gráfica (Wayland/Hyprland)
systemctl --user start --no-block spook-overlay.service
```

## Bridge IA (relay → Arch)

O relay (namespace `/ia`) recebe tool-calls da IA (Groq) e encaminha via Socket.IO para o Arch:

| Evento (relay → Arch) | Handler no Arch | Executa |
|----------------------|-----------------|---------|
| `ia_executar_scan` | `on_ia_executar_scan` | `executar_scan_ia(scan, alvo, portas)` |
| `ia_executar_comando` | `on_ia_executar_comando` | `executar_comando_ia(comando)` |
| `ia_obter_info` | `on_ia_obter_info` | `coletar_info_servidor()` + `coletar_info_celular()` |

O Arch devolve o resultado via `ia_executar_scan|comando|info` (namespace default) pro relay, que continua a conversa com a IA e emite `chat_ia_resposta` final.

### Catálogo de scans (SCANS_CMD_IA)

`LIVE HOST`, `NETWORK SCANNER`, `COMMON PORTS`, `FULL PORTS`, `SERVICES`, `OS DETECTION`, `COMPLETE SCAN`, `VULN SCAN`, `VULN TARGETED`, `BANNER GRAB`, `HTTP HEADERS`, `HTTP RESPONSE`, `WHATWEB`, `GOBUSTER DIRS`, `NIKTO`, `DNS RECORDS`, `DNS ANY`, `SUBDOMAINS`, `SMB ENUM`, `FTP ANON`, `SSL/TLS INFO`, `WHOIS`, `TRACEROUTE`, `MY NETWORK`, `LOCAL ENUM`, `SUID FIND`, `CAPABILITIES`, `TERMUX SERVICES`, `WIFI INFO`, `TCP CONNECT TEST`, `LOG ANALYZER`, `HASH ID`, `JOHN`, `JOHN SHOW`, `HASHCAT MD5`, `AUTO PENTEST`.

### Catálogo de comandos (CATALOGO_COMANDOS)

`sistema`: Lock Screen, Suspend, **Shutdown**, **Reboot**, Reload WM, Airplane Mode, Radio On  
`captura`: Screenshot  
`diagnostics`: Network Interfaces, Local Routes, DNS Configuration, Listening Ports, Tailscale Status  
`info`: Public IP  
`midia`: Play/Pause, Next, Prev, Volume Up/Down, Brightness Up/Down  

**Comandos com `"confirmar": true` (Suspend, Shutdown, Reboot) são recusados pela IA** — o app pede confirmação na tela; a IA não consegue confirmar.

## Segurança

- Token de pareamento em `~/.pentestlink/token_sessao.txt` (igual no relay/app)
- `validar_conexao_socket`: `hmac.compare_digest` (tempo constante), não loga token
- `/ia` namespace **exige token** (antes era aberto)
- `shlex.quote(alvo)` em scans (alvo vem da IA = texto não confiável)
- CORS restrito por `SPOOK_CORS_ORIGINS` (env)
- Overlay passa token no connect do `/ia`

## Hub Store (local-first, no cloud)

- Armazenamento local puro em `SPOOK_DADOS` (chat, tasks, media, finance, pad, relatorios, livros, horas, localizacao)
- Escrita atômica (.tmp + os.replace) protegida por locks (RLock)
- Tasks: um arquivo por task em `SPOOK_TASKS_DIR/<id>.json`
- Lapides de chat (`_apagados_chat.json`) impedem ressurreição de msg apagada
- Finance: espelho `spook_finance_local` + cache `spook_finance_cache.json`, merge field-level + per-installment (LWW por timestamp)
- Replicação Umbrel -> Oracle via Tailscale rsync (spook-sync-oracle.sh/timer no Umbrel)
- Failover/auto-return entre Hubs via `hub_router.py` (exponential backoff no retorno ao primário)

## Logs

```bash
# Servidor
journalctl --user -u pentestlink.service -f
# Overlay
journalctl --user -u spook-overlay.service -f
# Arquivo
tail -f /tmp/server.log
```

## Licença

MIT — uso pessoal/estudo.
