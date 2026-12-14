#!/usr/bin/env python3
"""Restaura nos catalogos os scans testados e aprovados (so LIVE HOST ja estava).
Uso: restore_profiles.py <arquivo> [...]  (servidor.py, relay.py, TelaScans.kt, pad_store.py)
Reconstrói os blocos inteiros a partir da tabela PERFIS."""
import re
import sys
from pathlib import Path

# (nome, secao, descPT, descEN, templateApp, paramsKotlin, cmdIA_python_expr, entraArch)
PERFIS = [
    # ja estavam (mantidos para montar o bloco final completo)
    ("LIVE HOST", "NETWORK", "Ping sweep — verifica se hosts respondem.", "Ping sweep — checks if hosts respond.", "nmap -sn", "", '"nmap -sn {alvo}"', True),
    ("NETWORK SCANNER", "NETWORK", "Descobre hosts em um CIDR autorizado.", "Discovers hosts on an authorized CIDR.", "nmap -sn", "", '"nmap -sn {alvo}"', True),
    ("COMMON PORTS", "NETWORK", "Top 100 portas TCP mais usadas.", "Top 100 most used TCP ports.", "nmap -sT --top-ports 100", "", '"nmap -sT --top-ports 100 {alvo}"', True),
    ("FAST NMAP GATEWAY", "NETWORK", "Portas comuns do gateway informado.", "Common ports of the specified gateway.", "nmap -sT --top-ports 100", "", '"nmap -sT --top-ports 100 {alvo}"', True),
    ("SPEED TEST", "NETWORK", "Velocidade de download (10 MB).", "Download speed test (10 MB).", "curl -s -o /dev/null -w 'bytes=%{size_download} tempo=%{time_total}s velocidade=%{speed_download} B/s http=%{http_code}' 'https://speed.cloudflare.com/__down?bytes=10000000'", ', precisaAlvo = false', "curl -s -o /dev/null -w 'bytes=%{size_download} tempo=%{time_total}s velocidade=%{speed_download} B/s http=%{http_code}' 'https://speed.cloudflare.com/__down?bytes=10000000'", True),
    ("SERVICES", "NETWORK", "Identifica serviços nas portas informadas.", "Identifies services on specified ports.", "nmap -sT -sV", ', precisaPortas = true', '"nmap -sT -sV -p {portas} {alvo}"', True),
    # restaurados (testados e aprovados)
    ("FULL PORTS", "NETWORK", "Todas as 65535 portas TCP, min-rate mais rápido.", "All 65535 TCP ports, faster min-rate.", "nmap -p- --min-rate 3000", "", '"nmap -p- --min-rate 3000 {alvo}"', True),
    ("OS DETECTION", "NETWORK", "Fingerprint de serviço; OS limitado sem root.", "Service fingerprint; OS limited without root.", "nmap -sT -sV --osscan-limit", "", '"nmap -sT -sV --osscan-limit {alvo}"', True),
    ("COMPLETE SCAN", "NETWORK", "Scripts padrão + detecção de versão.", "Default scripts + version detection.", "nmap -sC -sV", "", '"nmap -sC -sV {alvo}"', True),
    ("VULN SCAN", "NETWORK", "Scripts de vulnerabilidade do nmap contra o alvo.", "Nmap vulnerability scripts against the target.", "nmap --script vuln", "", '"nmap --script vuln {alvo}"', True),
    ("VULN TARGETED", "NETWORK", "Scripts vuln em 80,443,445,3389 (portas substituíveis).", "Vuln scripts on 80,443,445,3389 (override ports).", "nmap -sV --script vuln -p80,443,445,3389", ', precisaPortas = true', '"nmap -sV --script vuln -p {portas} {alvo}"', True),
    ("BANNER GRAB", "NETWORK", "Captura o banner do serviço com netcat.", "Grabs the service banner with netcat.", 'for p in {portas}; do echo "=== porta $p ==="; timeout 6 nc -nv {alvo} $p </dev/null; done', ', precisaPortas = true', '\'for p in {portas}; do echo "=== porta $p ==="; timeout 6 \' + _NC + \' -nv {alvo} "$p" < /dev/null; done\'', True),
    ("AGGRESSIVE SCAN", "NETWORK", "Varredura agressiva: versões, scripts padrão e rotas (top 100).", "Aggressive scan: versions, default scripts and routes (top 100).", "nmap -A --top-ports 100", "", '"nmap -A --top-ports 100 {alvo}"', True),
    ("SERVICE SCAN", "NETWORK", "Versões de serviço em todas as portas comuns abertas.", "Service versions on all common open ports.", "nmap -sT -sV --top-ports 100", "", '"nmap -sT -sV --top-ports 100 {alvo}"', True),
    ("HTTP HEADERS", "WEB", "Status e headers de uma URL autorizada.", "Status code and headers of an authorized URL.", "curl -I -L --max-redirs 3 --connect-timeout 10 --max-time 20", ', rotuloAlvo = "URL", exemploAlvo = "e.g.: http://192.0.2.1"', '"curl -I -L --max-redirs 3 --connect-timeout 10 --max-time 20 {alvo}"', True),
    ("HTTP RESPONSE", "WEB", "Primeiros 200 KB da página para inspeção local.", "First 200 KB of the page for local inspection.", "curl -L --max-redirs 3 --connect-timeout 10 --max-time 20 --range 0-204799", ', rotuloAlvo = "URL", exemploAlvo = "e.g.: http://192.0.2.1/page"', '"curl -L --max-redirs 3 --connect-timeout 10 --max-time 20 --range 0-204799 {alvo}"', True),
    ("GOBUSTER DIRS", "WEB", "Força diretórios web comuns.", "Brute-forces common web directories.", "gobuster dir -u {alvo} -w $HOME/wordlists/common.txt --no-error -b 403,404 -t 20 --timeout 5s", ', rotuloAlvo = "URL", exemploAlvo = "e.g.: http://192.0.2.1", ferramenta = "gobuster"', 'f"gobuster dir -u {{alvo}} -w {_WORDLIST_COMMON} --no-error -b 403,404"', True),
    ("NIKTO", "WEB", "Scan de vulnerabilidades de servidor web.", "Web server vulnerability scan.", "nikto -host", ', rotuloAlvo = "URL", exemploAlvo = "e.g.: http://192.0.2.1", ferramenta = "nikto"', '"nikto -host {alvo}"', True),
    ("TLS AUDIT", "WEB", "Certificado e cifras TLS aceitas (443).", "Certificate and accepted TLS ciphers (443).", "nmap --script ssl-enum-ciphers,ssl-cert -p443", "", '"nmap --script ssl-enum-ciphers,ssl-cert -p443 {alvo}"', True),
    ("DNS RECORDS", "ENUM", "Consulta registros DNS do domínio.", "Queries DNS records of the domain.", "nslookup", ', rotuloAlvo = "Domain", exemploAlvo = "e.g.: example.com"', '"nslookup {alvo}"', True),
    ("DNS ANY", "ENUM", "Consulta ANY contra um servidor DNS.", "ANY query against a DNS server.", "dig @{alvo} {extra} ANY", ', precisaExtra = true, rotuloAlvo = "DNS server", exemploAlvo = "e.g.: 192.0.2.1", rotuloExtra = "Domain", exemploExtra = "e.g.: example.com"', '"nslookup -type=any {alvo}"', True),
    ("SUBDOMAINS", "ENUM", "Força subdomínios DNS.", "Brute-forces DNS subdomains.", "gobuster dns -d {alvo} -w $HOME/wordlists/subdomains-top1million-5000.txt --no-error -t 50 --resolver ${SPOOK_DNS_RESOLVER:-1.1.1.1}:53", ', rotuloAlvo = "Domain", exemploAlvo = "e.g.: example.com", ferramenta = "gobuster"', 'f"gobuster dns -d {{alvo}} -w {_WORDLIST_SUBDOMAINS} --no-error --resolver ${{SPOOK_DNS_RESOLVER:-1.1.1.1}}:53"', True),
    ("SMB ENUM", "ENUM", "Enumera shares e usuários SMB.", "Enumerates SMB shares and users.", "nmap --script smb-enum-shares,smb-enum-users -p445", "", '"nmap --script smb-enum-shares,smb-enum-users -p445 {alvo}"', True),
    ("FTP ANON", "ENUM", "Verifica login FTP anônimo.", "Checks anonymous FTP login.", "nmap --script ftp-anon -p21", "", '"nmap --script ftp-anon -p21 {alvo}"', True),
    ("SSH AUDIT", "ENUM", "Algoritmos e métodos de autenticação SSH.", "SSH algorithms and auth methods enumeration.", "nmap --script ssh2-enum-algos,ssh-auth-methods -p22", "", '"nmap --script ssh2-enum-algos,ssh-auth-methods -p22 {alvo}"', True),
    ("SSL/TLS INFO", "ENUM", "Certificado e protocolo TLS do host.", "Certificate and TLS protocol of the host.", "openssl s_client -connect", ', rotuloAlvo = "host:443", exemploAlvo = "e.g.: example.com:443"', '"echo | openssl s_client -connect {alvo} 2>/dev/null | openssl x509 -noout -text 2>/dev/null | head -40"', True),
    ("WHOIS", "ENUM", "Consulta registro do domínio.", "Queries whois records for a domain.", "whois", ', rotuloAlvo = "Domain", exemploAlvo = "e.g.: example.com"', "_WHOIS_CMD", True),
    ("PUBLIC IP", "ENUM", "IP público visto da internet.", "Public IP seen from the internet.", "curl -fsS --max-time 10 https://ifconfig.me/ip", ', precisaAlvo = false', '"curl -fsS --max-time 10 https://ifconfig.me/ip"', True),
    ("MY NETWORK", "LOCAL", "Detalhes Wi-Fi visíveis ao Termux e hostname.", "Termux-visible Wi-Fi details and hostname.", "termux-wifi-connectioninfo; echo; hostname", ', precisaAlvo = false', '"ip -br addr; echo; hostname"', True),
    ("LOCAL ENUM", "LOCAL", "Identidade Termux, build Android, processos e bateria.", "Termux identity, Android build, processes, and battery.", "whoami; id; uname -a; echo; getprop ro.build.version.release; getprop ro.product.model; echo; ps aux; echo; termux-battery-status", ', precisaAlvo = false', '"whoami; id; uname -a; echo; uptime; echo; ps aux --sort=-%cpu | head -15"', True),
    ("SUID FIND", "LOCAL", "Arquivos SUID acessíveis pelo Termux.", "Finds SUID files accessible from Termux.", 'find "$PREFIX" "$HOME" -xdev -perm -4000 -type f -print 2>/dev/null', ', precisaAlvo = false', '"find / -xdev -perm -4000 -type f -print 2>/dev/null | head -30"', True),
    ("CAPABILITIES", "LOCAL", "Capabilities de arquivos acessíveis pelo Termux.", "Lists file capabilities accessible from Termux.", 'getcap -r "$PREFIX" "$HOME" 2>/dev/null', ', precisaAlvo = false', '"getcap -r /usr/bin /usr/sbin /bin 2>/dev/null | head -50"', True),
    ("TERMUX SERVICES", "LOCAL", "Serviços gerenciados pelo usuário no Termux.", "Lists user-managed Termux services.", 'ls -la "$PREFIX/var/service" 2>/dev/null; echo; sv status "$PREFIX/var/service"/* 2>/dev/null', ', precisaAlvo = false', None, False),
    ("WIFI INFO", "LOCAL", "Conexão Wi-Fi ativa visível ao Termux.", "Shows the active Wi-Fi connection visible to Termux.", "termux-wifi-connectioninfo", ', precisaAlvo = false', '"ip -br addr; nmcli -t -f NAME,TYPE connection show --active 2>/dev/null"', True),
    ("TCP CONNECT TEST", "LOCAL", "Testa host e porta TCP autorizados.", "Tests an authorized TCP host and port.", "nc -vz -w 5 {alvo} {portas}", ', precisaPortas = true, rotuloAlvo = "Host/IP", exemploAlvo = "e.g.: 192.0.2.1"', '\'for p in {portas}; do timeout 8 \' + _NC + \' -vz -w 5 {alvo} "$p"; done\'', True),
    ("LOG ANALYZER", "LOCAL", "Últimas linhas de log Android visíveis ao Termux.", "Last Android log lines visible to Termux.", "logcat -d -v threadtime | tail -n 200", ', precisaAlvo = false', '"journalctl --no-pager -n 200"', True),
    ("DEVICE HEALTH", "LOCAL", "Bateria, armazenamento, memória e uptime do celular.", "Phone battery, storage, memory and uptime.", "termux-battery-status; echo; df -h $HOME $PREFIX 2>/dev/null | head -5; grep MemAvailable /proc/meminfo; uptime", ', precisaAlvo = false', '"uptime; free -h; df -h / | head -5"', True),
    ("HASH ID", "CRACK", "Identifica o tipo do hash.", "Identifies the hash type.", "hashid", ', rotuloAlvo = "Hash", exemploAlvo = "e.g.: 5f4dcc3b5aa765d61d8327deb882cf99", ferramenta = "hashid"', None, False),
    ("JOHN", "CRACK", "Quebra MD5 via dicionário (rockyou completo no Poco).", "Cracks MD5 with a dictionary (full rockyou on the Poco).", "john --wordlist=$HOME/wordlists/rockyou.txt --format=Raw-MD5 {alvo}", ', rotuloAlvo = "MD5 hash", exemploAlvo = "e.g.: 5f4dcc3b5aa765d61d8327deb882cf99", ferramenta = "john (wrapper MD5 no Termux)"', None, False),
    ("JOHN SHOW", "CRACK", "Mostra senhas já quebradas no pot do john.", "Shows passwords already cracked in the john pot.", "john --show --format=Raw-MD5 {alvo}", ', rotuloAlvo = "MD5 hash", exemploAlvo = "e.g.: 5f4dcc3b5aa765d61d8327deb882cf99", ferramenta = "john (wrapper MD5 no Termux)"', None, False),
    ("HASHCAT MD5", "CRACK", "Quebra MD5 via dicionário (rockyou completo no Poco).", "Cracks MD5 with a dictionary (full rockyou on the Poco).", "hashcat -m 0 {alvo} $HOME/wordlists/rockyou.txt", ', rotuloAlvo = "MD5 hash", exemploAlvo = "e.g.: 5f4dcc3b5aa765d61d8327deb882cf99", ferramenta = "hashcat (wrapper MD5 no Termux)"', None, False),
    ("AUTO PENTEST", "AUTO", "recon.sh: descoberta → portas → serviços → HTTP → enum. Relatório no File Browser.", "recon.sh: discover → ports → services → HTTP → enum. Report to File Browser.", "recon.sh", "", '"recon.sh {alvo}"', True),
    ("WORKFLOW QUICK", "AUTO", "Cadeia rápida do agente: LIVE HOST → COMMON PORTS.", "Quick agent chain: LIVE HOST → COMMON PORTS.", "spook-workflow quick", "", None, False),
    ("WORKFLOW STANDARD", "AUTO", "Cadeia padrão do agente: LIVE HOST → COMMON PORTS → SERVICE SCAN → OS DETECTION.", "Standard agent chain: LIVE HOST → COMMON PORTS → SERVICE SCAN → OS DETECTION.", "spook-workflow standard", "", None, False),
    ("WORKFLOW DEEP", "AUTO", "Cadeia profunda do agente: LIVE HOST → FULL PORTS → COMPLETE SCAN → VULN TARGETED → AGGRESSIVE → SSH/TLS/SMB/FTP.", "Deep agent chain: LIVE HOST → FULL PORTS → COMPLETE SCAN → VULN TARGETED → AGGRESSIVE → SSH/TLS/SMB/FTP.", "spook-workflow deep", "", None, False),
]

SECOES = ["NETWORK", "WEB", "ENUM", "LOCAL", "CRACK", "AUTO"]


def bloco_catalogo():
    out = ["CATALOGO_SCANS = {"]
    for sec in SECOES:
        itens = [p for p in PERFIS if p[1] == sec and p[7]]
        if not itens:
            continue
        out.append(f'    "{sec}": [')
        for nome, _sec, pt, _en, _tpl, _par, _ia, _arch in itens:
            out.append(f"        ({nome!r}, {pt!r}),")
        out.append("    ],")
    out.append("}")
    return "\n".join(out) + "\n"


def bloco_cmd_ia():
    out = ["SCANS_CMD_IA = {"]
    for nome, _sec, _pt, _en, _tpl, _par, ia, arch in PERFIS:
        if arch and ia:
            val = ia if ia[:1] in ('"', "'", "f", "_") else repr(ia)
            out.append(f"    {nome!r}: {val},")
    out.append("}")
    return "\n".join(out) + "\n"


def kt_str(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("$", "${'$'}") + '"'


TEMPO_ESTIMADO = {
    "LIVE HOST": "~5 s", "NETWORK SCANNER": "~10 s", "COMMON PORTS": "~30 s",
    "FAST NMAP GATEWAY": "~30 s", "SERVICES": "~30 s", "FULL PORTS": "~2 min",
    "OS DETECTION": "~1 min", "COMPLETE SCAN": "~2 min", "VULN SCAN": "~2 min",
    "VULN TARGETED": "~2 min", "BANNER GRAB": "~10 s", "HTTP HEADERS": "~10 s",
    "HTTP RESPONSE": "~10 s", "WHATWEB": "~30 s", "GOBUSTER DIRS": "~1 min",
    "NIKTO": "~2 min", "DNS RECORDS": "~10 s", "DNS ANY": "~10 s",
    "SUBDOMAINS": "~1 min", "SMB ENUM": "~30 s", "FTP ANON": "~10 s",
    "SSL/TLS INFO": "~10 s", "WHOIS": "~10 s", "TRACEROUTE": "~30 s",
    "MY NETWORK": "~5 s", "LOCAL ENUM": "~10 s", "SUID FIND": "~30 s",
    "CAPABILITIES": "~30 s", "TERMUX SERVICES": "~5 s", "WIFI INFO": "~5 s",
    "TCP CONNECT TEST": "~10 s", "LOG ANALYZER": "~10 s", "HASH ID": "~5 s",
    "JOHN": "~1 min", "JOHN SHOW": "~5 s", "HASHCAT MD5": "~1 min",
    "AUTO PENTEST": "~3 min", "WORKFLOW QUICK": "~2 min", "WORKFLOW STANDARD": "~3 min",
    "WORKFLOW DEEP": "~10 min", "AGGRESSIVE SCAN": "~3 min", "SERVICE SCAN": "~2 min",
    "SSH AUDIT": "~30 s", "TLS AUDIT": "~1 min", "PUBLIC IP": "~10 s", "SPEED TEST": "~30 s",
    "DEVICE HEALTH": "~10 s",
}
FERRAMENTAS_OVERRIDE = {
    "JOHN": "john (wrapper MD5 no Termux)", "JOHN SHOW": "john (wrapper MD5 no Termux)",
    "HASHCAT MD5": "hashcat (wrapper MD5 no Termux)", "NIKTO": "nikto (wrapper no Termux)",
    "AUTO PENTEST": "recon.sh", "WORKFLOW QUICK": "spook-workflow (cadeia no agente Termux)",
    "WORKFLOW STANDARD": "spook-workflow (cadeia no agente Termux)",
    "WORKFLOW DEEP": "spook-workflow (cadeia no agente Termux)",
    "LOCAL ENUM": "whoami/id/uname/ps/termux-battery-status",
}
LIMITACOES_OVERRIDE = {
    "WHATWEB": "Ruby 4.0 no Termux: libs via RUBYLIB+shim Gem; gems.rb do WhatWeb corrigido.",
    "TRACEROUTE": "Usa ICMP (-I); traceroute UDP padrao nao responde no Android sem root.",
    "OS DETECTION": "Sem root: fingerprint limitado, SO frequentemente generico.",
    "SUBDOMAINS": "Resolver via $SPOOK_DNS_RESOLVER (padrao 1.1.1.1; DNS [::1] do Termux falha).",
    "JOHN": "Wrapper Python MD5/SHA1 via dicionario; rockyou completo no Poco (14,3M senhas).",
    "JOHN SHOW": "Depende do JOHN; le o pot ~/.john/john.pot.",
    "HASHCAT MD5": "Wrapper Python MD5-only (so -m 0); rockyou completo no Poco.",
    "WORKFLOW QUICK": "Cadeia executada pelo job manager do agente (/run); requer agente atualizado.",
    "WORKFLOW STANDARD": "Cadeia executada pelo job manager do agente (/run); requer agente atualizado.",
    "WORKFLOW DEEP": "Cadeia executada pelo job manager do agente (/run); longa, cancelavel pelo app.",
    "SUID FIND": "Pode retornar vazio no Termux (sem binarios SUID acessiveis).",
    "CAPABILITIES": "Pode retornar vazio sem privilegios no Termux.",
    "MY NETWORK": "SSID/BSSID podem vir ocultos por restricao do Android.",
    "WIFI INFO": "SSID/BSSID podem vir ocultos por restricao do Android.",
    "NIKTO": "Wrapper ~/bin/nikto encaminha args ao nikto.pl; TLS nao disponivel (so HTTP).",
}
IMPACTO_ALTO = {"FULL PORTS", "VULN SCAN", "VULN TARGETED", "AUTO PENTEST", "JOHN", "HASHCAT MD5", "AGGRESSIVE SCAN", "SERVICE SCAN", "WORKFLOW STANDARD", "WORKFLOW DEEP"}


def meta(p):
    nome, sec, _pt, en, tpl, _params, _ia, _arch = p
    if nome in ("HASH ID", "JOHN SHOW"):
        impacto = "Baixo"
    elif nome in IMPACTO_ALTO or sec == "CRACK":
        impacto = "Alto"
    elif sec == "LOCAL":
        impacto = "Baixo"
    else:
        impacto = "Médio"
    ferr = FERRAMENTAS_OVERRIDE.get(nome) or \
        tpl.replace("{alvo}", "").replace("{portas}", "").replace("{extra}", "").strip().split(" ")[0].split(";")[0].strip()
    lim = LIMITACOES_OVERRIDE.get(nome, "Sem root no Termux; usar apenas em redes autorizadas.")
    return (en, impacto, TEMPO_ESTIMADO.get(nome, "~1 min"), ferr, lim, "Texto (terminal) + DOCX no hub")


def bloco_fichas():
    out = ["FICHAS_SCANS = {"]
    for p in PERFIS:
        obj, imp, tempo, ferr, lim, fmt = meta(p)
        out.append(f"    {p[0]!r}: {{'objetivo': {obj!r}, 'impacto': {imp!r}, "
                   f"'tempo_estimado': {tempo!r}, 'ferramentas': {ferr!r}, "
                   f"'limitacoes': {lim!r}, 'formato_saida': {fmt!r}}},")
    out.append("}")
    return "\n".join(out) + "\n"


def bloco_perfis():
    out = ["private val perfisScan = listOf("]
    for p in PERFIS:
        nome, sec, _pt, en, tpl, params, _ia, _arch = p
        obj, imp, tempo, ferr, lim, fmt = meta(p)
        out.append(f"    PerfilScan({kt_str(nome)}, {kt_str(en)}, {kt_str(tpl)}, secao = {kt_str(sec)}{params}, "
                   f"objetivo = {kt_str(obj)}, impacto = {kt_str(imp)}, tempoEstimado = {kt_str(tempo)}, "
                   f"ferramentas = {kt_str(ferr)}, limitacoes = {kt_str(lim)}, formatoSaida = {kt_str(fmt)}),")
    out.append(")")
    return "\n".join(out) + "\n"


def bloco_pad_set():
    out = ["_SCANS_PERFIS = {"]
    for nome, *_ in PERFIS:
        out.append(f"    {nome!r},")
    out.append("}")
    return "\n".join(out) + "\n"


def processa(p: Path):
    s = p.read_text(encoding="utf-8")
    n = 0
    if p.name == "TelaScans.kt":
        s, c = re.subn(r'private val perfisScan = listOf\(.*?\n\)\n', lambda m: bloco_perfis(), s, count=1, flags=re.S)
        n += c
    elif p.name == "pad_store.py":
        s, c = re.subn(r'_SCANS_PERFIS = \{.*?\n\}\n', lambda m: bloco_pad_set(), s, count=1, flags=re.S)
        n += c
    else:
        s, c = re.subn(r'CATALOGO_SCANS = \{.*?\n\}\n', lambda m: bloco_catalogo(), s, count=1, flags=re.S)
        n += c
        if p.name == "servidor.py":
            s, c = re.subn(r'SCANS_CMD_IA = \{.*?\n\}\n', lambda m: bloco_cmd_ia(), s, count=1, flags=re.S)
            n += c
            padrao_fichas = re.compile(r'FICHAS_SCANS = \{.*?\n\}\n', re.S)
            if padrao_fichas.search(s):
                s, c = padrao_fichas.subn(lambda m: bloco_fichas(), s, count=1)
                n += c
            else:
                m = re.search(r'SCANS_CMD_IA = \{.*?\n\}\n', s, flags=re.S)
                if m:
                    s = s[:m.end()] + "\n" + bloco_fichas() + s[m.end():]
                    n += 1
    if n:
        p.write_text(s, encoding="utf-8")
    print(f"{p}: {n} bloco(s) reconstruido(s)")
    return n


for nome in sys.argv[1:]:
    processa(Path(nome))
