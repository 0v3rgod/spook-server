#!/data/data/com.termux/files/usr/bin/python
# -*- coding: utf-8 -*-
"""Agente HTTP do Spook no Termux.

Substitui o Intent RUN_COMMAND (que o Termux 0.118+ bloqueia com
"Can't start from invalid source"). O app Android chama este agente em
127.0.0.1:8021 e recebe o resultado do scan, que ja sobe pro relay (/upload)
e cai no chat + Drive.

Exigite o token de sessao em toda request (mesmo nivel de confianca do
RUN_COMMAND, que tambem executava comando arbitrario).
"""
import glob, json, os, re, shlex, signal, subprocess, threading, time, urllib.request, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOME = os.path.expanduser("~")
BIN = os.path.join(HOME, "bin")
SCANS = os.path.join(HOME, "spook_scan")
PENDENTE = os.path.join(SCANS, "pending")
PREF = os.path.join(HOME, ".pentestlink", "token_sessao.txt")


def _config_local():
    """Enderecos locais em ~/.config/spook/hosts.json (fora do repositorio)."""
    try:
        with open(os.path.join(HOME, ".config", "spook", "hosts.json"), encoding="utf-8") as _f:
            return json.load(_f)
    except Exception:
        return {}


_CONFIG_LOCAL = _config_local()
RELAY = (os.environ.get("SPOOK_RELAY")
         or "http://%s:5000" % (((_CONFIG_LOCAL.get("ips") or {}).get("umbrel")) or "127.0.0.1"))
os.environ.setdefault("SPOOK_DNS_RESOLVER", str(_CONFIG_LOCAL.get("dns_resolver") or "1.1.1.1"))
PORTA = int(os.environ.get("SPOOK_AGENTE_PORTA", "8021"))
TOKEN = (os.environ.get("SPOOK_TOKEN") or "").strip()
TIMEOUT_PADRAO = 300

for d in (BIN, SCANS, PENDENTE, os.path.dirname(PREF)):
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        pass

_ult = {}
_lock = threading.Lock()
_PROCS = {}
_PROCS_LOCK = threading.Lock()
_CANCELADOS = set()


def _token_ok(tok):
    return bool(tok) and tok == TOKEN


def _rodar(cmd, destino, timeout, cabecalho="", job_id=None):
    """Executa cmd via sh -c, espelhando no log. Devolve (rc, bytes)."""
    env = os.environ.copy()
    env["PATH"] = BIN + ":" + os.path.join(HOME, ".local", "bin") + ":" + env.get("PATH", "")
    p = None
    try:
        with open(destino, "wb") as arq:
            arq.write(cabecalho.encode())
            arq.flush()
            p = subprocess.Popen(["sh", "-c", cmd], stdout=arq, stderr=arq,
                                 env=env, cwd=HOME, start_new_session=True)
            if job_id:
                with _PROCS_LOCK:
                    _PROCS[job_id] = p
            try:
                rc = p.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except Exception:
                    try: p.kill()
                    except Exception: pass
                p.wait()
                rc = 124
    except Exception as e:
        with open(destino, "ab") as arq:
            arq.write(("\n[agente] erro ao executar: %s\n" % e).encode())
        rc = 127
    finally:
        if job_id:
            with _PROCS_LOCK:
                _PROCS.pop(job_id, None)
    try:
        with open(destino, "ab") as arq:
            arq.write(_rodape().encode())
    except Exception:
        pass
    try:
        nbytes = os.path.getsize(destino)
    except Exception:
        nbytes = 0
    return rc, nbytes


LIMITE_SAIDA = 30000

_LIXO = re.compile(r"[^A-Za-z0-9._-]+")


def _slug(txt, limite=40):
    return _LIXO.sub("_", (txt or "").strip()).strip("_")[:limite] or "alvo"


def _nome_arquivo(nome, alvo, sid):
    """Nome legivel no Drive: PERFIL_alvo_AAAAMMDD-HHMMSS[_sid].log"""
    carimbo = time.strftime("%Y%m%d-%H%M%S")
    partes = [_slug(nome, 28)]
    if alvo:
        partes.append(_slug(alvo, 40))
    partes.append(carimbo)
    return "%s_%s.log" % ("_".join(partes), _slug(sid, 8))


def _cabecalho(nome, alvo, cmd, sid, inv=""):
    """Bloco formatado que abre o relatorio (vai para o Drive e para a tela)."""
    when = time.strftime("%Y-%m-%d %H:%M:%S %z")
    host = os.uname().nodename
    linhas = [
        "=" * 68,
        "  SPOOK  //  SCAN REPORT",
        "=" * 68,
        "  PROFILE  : %s" % (nome or "-"),
        "  TARGET   : %s" % (alvo or "-"),
        "  HOST     : %s" % host,
        "  DATE     : %s" % when,
        "  ID       : %s" % sid,
    ]
    if inv:
        linhas.append("  INVESTIGATION : %s" % inv)
    linhas += [
        "-" * 68,
        "",
        "  $ %s" % cmd,
        "",
        "-" * 68,
        "",
    ]
    return "\n".join(linhas)


def _rodape():
    return "\n".join([
        "",
        "=" * 68,
        "  END OF REPORT  //  SPOOK",
        "=" * 68,
        "",
    ])


def _ler_saida(log):
    """Conteudo do log para o app mostrar na tela, sem precisar baixar do Drive."""
    try:
        with open(log, "rb") as arq:
            bruto = arq.read(LIMITE_SAIDA + 1)
    except Exception as e:
        return "", False
    truncado = len(bruto) > LIMITE_SAIDA
    if truncado:
        bruto = bruto[:LIMITE_SAIDA]
    return bruto.decode("utf-8", "replace"), truncado


def _subir(log, nome, texto, token):
    """POST /upload no relay (multipart via curl)."""
    url = RELAY + "/upload"
    cmd = ["curl", "-s", "-m", "120", "--max-time", "150", "-X", "POST", url,
           "-H", "Authorization: Bearer " + token,
           "-F", "file=@" + log,
           "-F", "texto=" + (texto or nome),
           "-F", "tipo=arquivo",
           # relatorio de scan vai para gdrive:SPOOK/relatorios, que e a pasta
           # que o botao REPORTS do app abre (media e so para anexo de chat)
           "-F", "pasta=relatorios",
           "-w", "\\n%{http_code}"]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=180).stdout
    except Exception as e:
        return {"ok": False, "erro": str(e)}
    corpo, _, code = out.rpartition("\n")
    ok = code.strip() == "200"
    dados = {}
    try:
        dados = json.loads(corpo.strip() or "{}")
    except Exception:
        dados = {"raw": corpo.strip()[:200]}
    return {"ok": ok, "http": code.strip(), "resposta": dados}


def _enfileirar(log, nome, texto):
    """Upload falhou: guarda sidecar para reenvio automatico posterior."""
    try:
        os.makedirs(PENDENTE, exist_ok=True)
        meta = {"log": os.path.basename(log), "nome": nome, "texto": texto or nome,
                "tentativas": 0, "enfileirado_em": time.strftime("%Y-%m-%dT%H:%M:%S")}
        dest = os.path.join(PENDENTE, os.path.basename(log) + ".json")
        tmp = dest + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False)
        os.replace(tmp, dest)
        print("[spook-agente] upload pendente enfileirado: %s" % os.path.basename(log), flush=True)
        return True
    except Exception as e:
        print("[spook-agente] falha ao enfileirar upload: %s" % e, flush=True)
        return False


def _tentar_pendentes():
    try:
        arquivos = sorted(glob.glob(os.path.join(PENDENTE, "*.json")))
    except Exception:
        return
    for arq in arquivos:
        try:
            meta = json.load(open(arq, encoding="utf-8"))
        except Exception:
            continue
        log = os.path.join(SCANS, os.path.basename(meta.get("log", "")))
        if not os.path.exists(log):
            try: os.unlink(arq)
            except Exception: pass
            continue
        up = _subir(log, meta.get("nome") or "scan", meta.get("texto") or "", TOKEN)
        if up.get("ok"):
            try: os.unlink(arq)
            except Exception: pass
            print("[spook-agente] upload pendente concluido: %s" % meta.get("log"), flush=True)
        else:
            meta["tentativas"] = int(meta.get("tentativas") or 0) + 1
            try:
                with open(arq, "w", encoding="utf-8") as f:
                    json.dump(meta, f, ensure_ascii=False)
            except Exception:
                pass


def _loop_pendentes():
    while True:
        _tentar_pendentes()
        time.sleep(60)


# Tool Registry gerado de scans_catalogo_gen.py (PERFIS) — nao editar a mao
REGISTRY = {
    'live_host': {'nome': 'LIVE HOST', 'template': 'nmap -sn', 'timeout': 180, 'precisa_portas': False, 'precisa_alvo': True},
    'network_scanner': {'nome': 'NETWORK SCANNER', 'template': 'nmap -sn', 'timeout': 180, 'precisa_portas': False, 'precisa_alvo': True},
    'common_ports': {'nome': 'COMMON PORTS', 'template': 'nmap -sT --top-ports 100', 'timeout': 180, 'precisa_portas': False, 'precisa_alvo': True},
    'fast_nmap_gateway': {'nome': 'FAST NMAP GATEWAY', 'template': 'nmap -sT --top-ports 100', 'timeout': 180, 'precisa_portas': False, 'precisa_alvo': True},
    'speed_test': {'nome': 'SPEED TEST', 'template': "curl -s -o /dev/null -w 'bytes=%{size_download} tempo=%{time_total}s velocidade=%{speed_download} B/s http=%{http_code}' 'https://speed.cloudflare.com/__down?bytes=10000000'", 'timeout': 180, 'precisa_portas': False, 'precisa_alvo': False},
    'services': {'nome': 'SERVICES', 'template': 'nmap -sT -sV', 'timeout': 180, 'precisa_portas': True, 'precisa_alvo': True},
    'full_ports': {'nome': 'FULL PORTS', 'template': 'nmap -p- --min-rate 3000', 'timeout': 300, 'precisa_portas': False, 'precisa_alvo': True},
    'os_detection': {'nome': 'OS DETECTION', 'template': 'nmap -sT -sV --osscan-limit', 'timeout': 180, 'precisa_portas': False, 'precisa_alvo': True},
    'complete_scan': {'nome': 'COMPLETE SCAN', 'template': 'nmap -sC -sV', 'timeout': 240, 'precisa_portas': False, 'precisa_alvo': True},
    'vuln_scan': {'nome': 'VULN SCAN', 'template': 'nmap --script vuln', 'timeout': 240, 'precisa_portas': False, 'precisa_alvo': True},
    'vuln_targeted': {'nome': 'VULN TARGETED', 'template': 'nmap -sV --script vuln -p80,443,445,3389', 'timeout': 240, 'precisa_portas': True, 'precisa_alvo': True},
    'banner_grab': {'nome': 'BANNER GRAB', 'template': 'for p in {portas}; do echo "=== porta $p ==="; timeout 6 nc -nv {alvo} $p </dev/null; done', 'timeout': 180, 'precisa_portas': True, 'precisa_alvo': True},
    'aggressive_scan': {'nome': 'AGGRESSIVE SCAN', 'template': 'nmap -A --top-ports 100', 'timeout': 300, 'precisa_portas': False, 'precisa_alvo': True},
    'service_scan': {'nome': 'SERVICE SCAN', 'template': 'nmap -sT -sV --top-ports 100', 'timeout': 240, 'precisa_portas': False, 'precisa_alvo': True},
    'http_headers': {'nome': 'HTTP HEADERS', 'template': 'curl -I -L --max-redirs 3 --connect-timeout 10 --max-time 20', 'timeout': 180, 'precisa_portas': False, 'precisa_alvo': True},
    'http_response': {'nome': 'HTTP RESPONSE', 'template': 'curl -L --max-redirs 3 --connect-timeout 10 --max-time 20 --range 0-204799', 'timeout': 180, 'precisa_portas': False, 'precisa_alvo': True},
    'gobuster_dirs': {'nome': 'GOBUSTER DIRS', 'template': 'gobuster dir -u {alvo} -w $HOME/wordlists/common.txt --no-error -b 403,404 -t 20 --timeout 5s', 'timeout': 240, 'precisa_portas': False, 'precisa_alvo': True},
    'nikto': {'nome': 'NIKTO', 'template': 'nikto -host', 'timeout': 240, 'precisa_portas': False, 'precisa_alvo': True},
    'tls_audit': {'nome': 'TLS AUDIT', 'template': 'nmap --script ssl-enum-ciphers,ssl-cert -p443', 'timeout': 240, 'precisa_portas': False, 'precisa_alvo': True},
    'dns_records': {'nome': 'DNS RECORDS', 'template': 'nslookup', 'timeout': 180, 'precisa_portas': False, 'precisa_alvo': True},
    'dns_any': {'nome': 'DNS ANY', 'template': 'dig @{alvo} {extra} ANY', 'timeout': 180, 'precisa_portas': False, 'precisa_alvo': True},
    'subdomains': {'nome': 'SUBDOMAINS', 'template': 'gobuster dns -d {alvo} -w $HOME/wordlists/subdomains-top1million-5000.txt --no-error -t 50 --resolver ${SPOOK_DNS_RESOLVER:-1.1.1.1}:53', 'timeout': 240, 'precisa_portas': False, 'precisa_alvo': True},
    'smb_enum': {'nome': 'SMB ENUM', 'template': 'nmap --script smb-enum-shares,smb-enum-users -p445', 'timeout': 180, 'precisa_portas': False, 'precisa_alvo': True},
    'ftp_anon': {'nome': 'FTP ANON', 'template': 'nmap --script ftp-anon -p21', 'timeout': 180, 'precisa_portas': False, 'precisa_alvo': True},
    'ssh_audit': {'nome': 'SSH AUDIT', 'template': 'nmap --script ssh2-enum-algos,ssh-auth-methods -p22', 'timeout': 180, 'precisa_portas': False, 'precisa_alvo': True},
    'ssl_tls_info': {'nome': 'SSL/TLS INFO', 'template': 'openssl s_client -connect', 'timeout': 180, 'precisa_portas': False, 'precisa_alvo': True},
    'whois': {'nome': 'WHOIS', 'template': 'whois', 'timeout': 180, 'precisa_portas': False, 'precisa_alvo': True},
    'public_ip': {'nome': 'PUBLIC IP', 'template': 'curl -fsS --max-time 10 https://ifconfig.me/ip', 'timeout': 180, 'precisa_portas': False, 'precisa_alvo': False},
    'my_network': {'nome': 'MY NETWORK', 'template': 'termux-wifi-connectioninfo; echo; hostname', 'timeout': 180, 'precisa_portas': False, 'precisa_alvo': False},
    'local_enum': {'nome': 'LOCAL ENUM', 'template': 'whoami; id; uname -a; echo; getprop ro.build.version.release; getprop ro.product.model; echo; ps aux; echo; termux-battery-status', 'timeout': 180, 'precisa_portas': False, 'precisa_alvo': False},
    'suid_find': {'nome': 'SUID FIND', 'template': 'find "$PREFIX" "$HOME" -xdev -perm -4000 -type f -print 2>/dev/null', 'timeout': 180, 'precisa_portas': False, 'precisa_alvo': False},
    'capabilities': {'nome': 'CAPABILITIES', 'template': 'getcap -r "$PREFIX" "$HOME" 2>/dev/null', 'timeout': 180, 'precisa_portas': False, 'precisa_alvo': False},
    'termux_services': {'nome': 'TERMUX SERVICES', 'template': 'ls -la "$PREFIX/var/service" 2>/dev/null; echo; sv status "$PREFIX/var/service"/* 2>/dev/null', 'timeout': 180, 'precisa_portas': False, 'precisa_alvo': False},
    'wifi_info': {'nome': 'WIFI INFO', 'template': 'termux-wifi-connectioninfo', 'timeout': 180, 'precisa_portas': False, 'precisa_alvo': False},
    'tcp_connect_test': {'nome': 'TCP CONNECT TEST', 'template': 'nc -vz -w 5 {alvo} {portas}', 'timeout': 180, 'precisa_portas': True, 'precisa_alvo': True},
    'log_analyzer': {'nome': 'LOG ANALYZER', 'template': 'logcat -d -v threadtime | tail -n 200', 'timeout': 180, 'precisa_portas': False, 'precisa_alvo': False},
    'device_health': {'nome': 'DEVICE HEALTH', 'template': 'termux-battery-status; echo; df -h $HOME $PREFIX 2>/dev/null | head -5; grep MemAvailable /proc/meminfo; uptime', 'timeout': 180, 'precisa_portas': False, 'precisa_alvo': False},
    'hash_id': {'nome': 'HASH ID', 'template': 'hashid', 'timeout': 180, 'precisa_portas': False, 'precisa_alvo': True},
    'john': {'nome': 'JOHN', 'template': 'john --wordlist=$HOME/wordlists/rockyou.txt --format=Raw-MD5 {alvo}', 'timeout': 180, 'precisa_portas': False, 'precisa_alvo': True},
    'john_show': {'nome': 'JOHN SHOW', 'template': 'john --show --format=Raw-MD5 {alvo}', 'timeout': 30, 'precisa_portas': False, 'precisa_alvo': True},
    'hashcat_md5': {'nome': 'HASHCAT MD5', 'template': 'hashcat -m 0 {alvo} $HOME/wordlists/rockyou.txt', 'timeout': 180, 'precisa_portas': False, 'precisa_alvo': True},
    'auto_pentest': {'nome': 'AUTO PENTEST', 'template': 'recon.sh', 'timeout': 300, 'precisa_portas': False, 'precisa_alvo': True},
}



# Registry externo (~BIN/spook_tools.json) sobrepoe o embutido quando presente.
try:
    _reg_ext = os.path.join(BIN, "spook_tools.json")
    if os.path.exists(_reg_ext):
        for _k, _v in json.load(open(_reg_ext, encoding="utf-8")).items():
            if not _k.startswith("workflow_"):
                REGISTRY[_k] = _v
except Exception:
    pass

WORKFLOWS = {
    "quick": {"nome": "WORKFLOW QUICK",
              "passos": ["live_host", "common_ports"]},
    "standard": {"nome": "WORKFLOW STANDARD",
                 "passos": ["live_host", "common_ports", "service_scan", "os_detection"]},
    "deep": {"nome": "WORKFLOW DEEP",
             "passos": ["live_host", "full_ports", "complete_scan", "vuln_targeted",
                        "aggressive_scan", "ssh_audit", "tls_audit", "smb_enum", "ftp_anon"]},
}


def _montar_cmd(tool, alvo, portas, extra):
    ent = REGISTRY.get(tool)
    if not ent:
        return None, "tool desconhecida: %s" % tool
    if ent.get("precisa_alvo", True) and not alvo:
        return None, "alvo obrigatorio"
    if alvo and (len(alvo) > 512 or not re.fullmatch(r"[A-Za-z0-9._\-/:?=&_%$@+=\[\],~ ]+", alvo)):
        return None, "alvo invalido"
    if portas and not re.fullmatch(r"[0-9,\- ]+", portas):
        return None, "portas invalidas"
    if extra and (len(extra) > 512 or not re.fullmatch(r"[A-Za-z0-9._\-/:?=&_%$@+=\[\],~ ]+", extra)):
        return None, "extra invalido"
    tpl = ent["template"]
    if "{alvo}" in tpl or "{portas}" in tpl or "{extra}" in tpl:
        if "for p in {portas}" in tpl:
            portas_val = " ".join(re.findall(r"\d+", portas))
        else:
            portas_val = shlex.quote(portas)
        cmd = tpl.replace("{alvo}", shlex.quote(alvo)).replace("{portas}", portas_val).replace("{extra}", shlex.quote(extra))
    else:
        cmd = tpl
        if ent.get("precisa_portas") and portas:
            cmd += " -p " + shlex.quote(portas)
        if ent.get("precisa_alvo", True) and alvo:
            cmd += " " + shlex.quote(alvo)
    return re.sub(r" +", " ", cmd).strip(), ""


def _executar_job(job_id, nome, cmd, alvo, tmo, tok, inv=""):
    with _lock:
        _ult[job_id] = {"id": job_id, "nome": nome, "estado": "rodando",
                        "inicio": time.time(), "investigation": inv}
    log = os.path.join(SCANS, _nome_arquivo(nome, alvo, job_id))
    rc, nbytes = _rodar(cmd, log, tmo, _cabecalho(nome, alvo, cmd, job_id, inv), job_id=job_id)
    up = _subir(log, nome, nome, tok)
    enfileirado = False if up.get("ok") else _enfileirar(log, nome, nome)
    saida, truncado = _ler_saida(log)
    cancelado = job_id in _CANCELADOS
    res = {"id": job_id, "nome": nome, "rc": rc, "bytes": nbytes,
           "log": os.path.basename(log), "estado": "cancelado" if cancelado else "fim",
           "upload": up, "enfileirado": enfileirado, "investigation": inv,
           "saida": saida, "saida_truncada": truncado,
           "duracao": round(time.time() - _ult.get(job_id, {}).get("inicio", time.time()), 1)}
    with _lock:
        _ult[job_id] = res
    _CANCELADOS.discard(job_id)




def _executar_workflow(job_id, wf_slug, alvo, tok, inv=""):
    """Roda a cadeia de passos em sequencia; cada passo vira um relatorio
    proprio (com a mesma INVESTIGATION) e, no fim, um resumo WORKFLOW vai
    como relatorio extra. /cancel <job_id> derruba o passo em curso."""
    wf = WORKFLOWS[wf_slug]
    nome = wf["nome"]
    passos = wf["passos"]
    inicio = time.time()
    with _lock:
        _ult[job_id] = {"id": job_id, "nome": nome, "estado": "rodando",
                        "inicio": inicio, "investigation": inv,
                        "workflow": wf_slug, "passos": [], "passo_atual": None}
    resultados = []
    cancelado = False
    for slug in passos:
        if job_id in _CANCELADOS:
            cancelado = True
            break
        ent = REGISTRY.get(slug)
        if not ent:
            resultados.append({"tool": slug, "nome": slug, "rc": 127,
                               "log": "", "duracao": 0.0, "upload_ok": False,
                               "enfileirado": False, "estado": "erro",
                               "erro": "tool ausente no registry"})
            continue
        cmd, erro = _montar_cmd(slug, alvo, "", "")
        if erro:
            resultados.append({"tool": slug, "nome": ent.get("nome") or slug,
                               "rc": 400, "log": "", "duracao": 0.0,
                               "upload_ok": False, "enfileirado": False,
                               "estado": "erro", "erro": erro})
            continue
        nome_passo = ent.get("nome") or slug
        with _lock:
            _ult[job_id]["passo_atual"] = nome_passo
            _ult[job_id]["passos"] = list(resultados)
        t0 = time.time()
        passo_sid = "%s-%s" % (job_id, slug)
        log = os.path.join(SCANS, _nome_arquivo(nome_passo, alvo, passo_sid))
        rc, nbytes = _rodar(cmd, log, int(ent.get("timeout") or TIMEOUT_PADRAO),
                            _cabecalho(nome_passo, alvo, cmd, passo_sid, inv),
                            job_id=job_id)
        up = _subir(log, nome_passo, nome_passo, tok)
        enfileirado = False if up.get("ok") else _enfileirar(log, nome_passo, nome_passo)
        item = {"tool": slug, "nome": nome_passo, "rc": rc, "bytes": nbytes,
                "log": os.path.basename(log), "duracao": round(time.time() - t0, 1),
                "upload_ok": bool(up.get("ok")), "enfileirado": enfileirado,
                "estado": "fim"}
        if job_id in _CANCELADOS:
            item["estado"] = "cancelado"
            resultados.append(item)
            cancelado = True
            with _lock:
                _ult[job_id]["passos"] = list(resultados)
                _ult[job_id]["passo_atual"] = None
            break
        resultados.append(item)
        with _lock:
            _ult[job_id]["passos"] = list(resultados)
            _ult[job_id]["passo_atual"] = None
    resumo_cmd = "workflow %s: %s" % (wf_slug, " -> ".join(passos))
    linhas = [_cabecalho(nome, alvo, resumo_cmd, job_id, inv), "Passos:", ""]
    for idx, r in enumerate(resultados, 1):
        linhas.append("%d. %s rc=%s %.1fs log=%s upload=%s%s estado=%s" % (
            idx, r.get("nome") or r.get("tool"), r.get("rc"), r.get("duracao") or 0.0,
            r.get("log") or "-", "ok" if r.get("upload_ok") else "falhou",
            " (enfileirado)" if r.get("enfileirado") else "", r.get("estado")))
        if r.get("erro"):
            linhas.append("    erro: %s" % r["erro"])
    ok = sum(1 for r in resultados if r.get("rc") == 0)
    linhas += ["",
               ("CANCELADO pelo usuario apos %d/%d passos (%d ok)" % (len(resultados), len(passos), ok))
               if cancelado else
               ("Workflow concluido: %d/%d passos ok" % (ok, len(passos))),
               "", _rodape()]
    texto_resumo = "\n".join(linhas)
    log_resumo = os.path.join(SCANS, _nome_arquivo(nome, alvo, job_id))
    try:
        with open(log_resumo, "w", encoding="utf-8") as arq:
            arq.write(texto_resumo)
    except Exception:
        pass
    up = _subir(log_resumo, nome, nome, tok)
    enfileirado = False if up.get("ok") else _enfileirar(log_resumo, nome, nome)
    saida, truncado = _ler_saida(log_resumo)
    try:
        nbytes = os.path.getsize(log_resumo)
    except Exception:
        nbytes = 0
    rc_final = -15 if cancelado else (0 if resultados and all(r.get("rc") == 0 for r in resultados) else 1)
    res = {"id": job_id, "nome": nome, "rc": rc_final, "bytes": nbytes,
           "log": os.path.basename(log_resumo),
           "estado": "cancelado" if cancelado else "fim",
           "upload": up, "enfileirado": enfileirado, "investigation": inv,
           "workflow": wf_slug, "passos": resultados, "passo_atual": None,
           "saida": saida, "saida_truncada": truncado,
           "duracao": round(time.time() - inicio, 1)}
    with _lock:
        _ult[job_id] = res
    _CANCELADOS.discard(job_id)


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _json(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path.rstrip("/") in ("/health", ""):
            return self._json(200, {"ok": True, "pid": os.getpid(),
                                    "relay": RELAY, "ultimos": list(_ult)[-5:]})
        if self.path.startswith("/status/"):
            did = self.path.rsplit("/", 1)[-1]
            with _lock:
                info = _ult.get(did)
            return self._json(200, info or {"erro": "scan desconhecido"})
        self._json(404, {"erro": "rota inexistente"})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        try:
            d = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return self._json(400, {"erro": "json invalido"})
        tok = (d.get("token") or self.headers.get("X-Spook-Token") or "").strip()
        if not _token_ok(tok):
            return self._json(403, {"erro": "token invalido"})
        caminho = self.path.rstrip("/")
        if caminho == "/cancel":
            jid = (d.get("job_id") or d.get("id") or "").strip()
            with _PROCS_LOCK:
                proc = _PROCS.get(jid)
            if proc:
                _CANCELADOS.add(jid)
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except Exception:
                    pass
                return self._json(200, {"ok": True, "job_id": jid, "cancelando": True})
            return self._json(200, {"ok": True, "job_id": jid, "cancelando": False})
        if caminho in ("/run", "/workflow"):
            tool = (d.get("tool") or "").strip()
            if caminho == "/workflow" and not tool:
                _wf = (d.get("workflow") or "").strip().lower()
                tool = ("workflow_" + _wf) if _wf else ""
            alvo = (d.get("alvo") or d.get("target") or "").strip()
            portas = (d.get("portas") or d.get("ports") or "").strip()
            extra = (d.get("extra") or "").strip()
            inv = re.sub(r"[^A-Za-z0-9 _\-]", "", (d.get("investigation") or "").strip())[:60]
            if tool.startswith("workflow_"):
                wf_slug = tool[len("workflow_"):]
                if wf_slug not in WORKFLOWS:
                    return self._json(400, {"erro": "workflow desconhecido: %s" % tool})
                _cmdv, _errov = _montar_cmd("live_host", alvo, "", "")
                if _errov:
                    return self._json(400, {"erro": _errov})
                job_id = uuid.uuid4().hex[:12]
                threading.Thread(target=_executar_workflow,
                                 args=(job_id, wf_slug, alvo, tok, inv),
                                 daemon=True).start()
                return self._json(202, {"job_id": job_id, "tool": tool,
                                        "estado": "rodando", "investigation": inv,
                                        "workflow": wf_slug})
            cmd, erro = _montar_cmd(tool, alvo, portas, extra)
            if erro:
                return self._json(400, {"erro": erro})
            ent = REGISTRY[tool]
            tmo = int(d.get("timeout") or ent.get("timeout") or TIMEOUT_PADRAO)
            tmo = max(5, min(tmo, 900))
            job_id = uuid.uuid4().hex[:12]
            threading.Thread(target=_executar_job,
                             args=(job_id, ent.get("nome") or tool, cmd, alvo, tmo, tok, inv),
                             daemon=True).start()
            return self._json(202, {"job_id": job_id, "tool": tool,
                                    "estado": "rodando", "investigation": inv})
        if caminho != "/scan":
            return self._json(404, {"erro": "rota inexistente"})

        sid = re.sub(r"[^A-Za-z0-9_.-]", "", d.get("id") or str(int(time.time())))
        nome = d.get("nome") or sid
        cmd = (d.get("cmd") or "").strip()
        if not cmd:
            return self._json(400, {"erro": "cmd vazio"})
        tmo = int(d.get("timeout") or TIMEOUT_PADRAO)

        try:
            with open(PREF, "w") as arq:
                arq.write(tok)
            os.chmod(PREF, 0o600)
        except Exception:
            pass

        with _lock:
            _ult[sid] = {"id": sid, "nome": nome, "estado": "rodando",
                         "inicio": time.time()}
        alvo = (d.get("alvo") or "").strip()
        log = os.path.join(SCANS, _nome_arquivo(nome, alvo, sid))
        rc, nbytes = _rodar(cmd, log, tmo, _cabecalho(nome, alvo, cmd, sid))
        up = _subir(log, nome, d.get("texto") or nome, tok)
        enfileirado = False if up.get("ok") else _enfileirar(log, nome, d.get("texto") or nome)
        saida, truncado = _ler_saida(log)
        res = {"id": sid, "nome": nome, "rc": rc, "bytes": nbytes,
               "log": os.path.basename(log), "estado": "fim", "upload": up, "enfileirado": enfileirado,
               "saida": saida, "saida_truncada": truncado,
               "duracao": round(time.time() - _ult.get(sid, {}).get("inicio", time.time()), 1)}
        with _lock:
            _ult[sid] = res
        self._json(200, res)


if __name__ == "__main__":
    # So no loopback por padrao: o agente EXECUTA comando arbitrario com o
    # token de sessao, e o token nao e um portao forte. Para acesso pela
    # rede, use ssh -L 8021:127.0.0.1:8021 ou SPOOK_AGENTE_BIND=0.0.0.0.
    bind = os.environ.get("SPOOK_AGENTE_BIND", "127.0.0.1")
    threading.Thread(target=_loop_pendentes, daemon=True).start()
    srv = ThreadingHTTPServer((bind, PORTA), H)
    srv.daemon_threads = True
    print("[spook-agente] escutando %s:%d relay=%s" % (bind, PORTA, RELAY), flush=True)
    srv.serve_forever()
