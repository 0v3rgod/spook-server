#!/usr/bin/env python3
"""Gera o snapshot de descoberta da LAN para o SPOOK Dashboard ler.

Roda `nmap -sn` na rede local (somente hosts na LAN autorizada) e monta o
network.json que o dashboard mescla com os hosts dos scans (dispositivos sem
scan aparecem tracejados, com o selo "sem scan").

Uso (a partir do Arch):
  python3 spook-dashboard/atualizar_rede.py                 # imprime o JSON
  python3 spook-dashboard/atualizar_rede.py --enviar        # scp p/ o Umbrel
  python3 spook-dashboard/atualizar_rede.py --rede 192.0.2.0/24 --enviar
"""
import argparse, json, subprocess, sys, tempfile
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

# No repo o spook_hosts.py fica na raiz; no Umbrel, ao lado do script.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from spook_hosts import ip as _host_ip


def _chave_ip(d):
    partes = d["ip"].split(".")
    return tuple(int(p) for p in partes) if all(p.isdigit() for p in partes) else (999, d["ip"])


def descobrir(rede):
    proc = subprocess.run(["nmap", "-sn", "-oX", "-", rede],
                          capture_output=True, text=True, timeout=600)
    if proc.returncode != 0:
        print(proc.stderr, file=sys.stderr)
        raise SystemExit("nmap falhou (rc=%s)" % proc.returncode)
    raiz = ET.fromstring(proc.stdout)
    dispositivos = []
    for host in raiz.iter("host"):
        status = host.find("status")
        if status is not None and status.get("state") != "up":
            continue
        ip = mac = vendor = ""
        for end in host.findall("address"):
            if end.get("addrtype") == "ipv4":
                ip = end.get("addr") or ""
            elif end.get("addrtype") == "mac":
                mac = end.get("addr") or ""
                vendor = end.get("vendor") or ""
        nome = ""
        hn = host.find("hostnames/hostname")
        if hn is not None:
            nome = hn.get("name") or ""
        if ip:
            dispositivos.append({"ip": ip, "nome": nome, "mac": mac, "vendor": vendor})
    dispositivos.sort(key=_chave_ip)
    return {"gerado_em": datetime.now().strftime("%d/%m/%Y %H:%M"),
            "fonte": "nmap -sn %s" % rede,
            "dispositivos": dispositivos}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--rede", default="",
                    help="CIDR a descobrir (padrao: /24 do gateway em hosts.json)")
    ap.add_argument("--enviar", action="store_true",
                    help="scp o network.json para umbrel:~/spook-dashboard/network.json")
    ap.add_argument("--saida", default="",
                    help="tambem gravar uma copia neste caminho local")
    args = ap.parse_args()
    if not args.rede:
        _gw = _host_ip("gateway")
        args.rede = ".".join(_gw.split(".")[:3]) + ".0/24" if _gw.count(".") == 3 else _gw + "/32"
    dados = descobrir(args.rede)
    texto = json.dumps(dados, ensure_ascii=False, indent=1)
    if args.saida:
        Path(args.saida).write_text(texto, encoding="utf-8")
    if args.enviar:
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                         encoding="utf-8") as arq:
            arq.write(texto)
            tmp = arq.name
        env = subprocess.run(["scp", "-o", "ConnectTimeout=10", tmp,
                              "umbrel:~/spook-dashboard/network.json"],
                             capture_output=True, text=True, timeout=180)
        print(env.stdout + env.stderr, file=sys.stderr)
        if env.returncode != 0:
            raise SystemExit("scp para o Umbrel falhou (rc=%s)" % env.returncode)
        print("[atualizar_rede] network.json enviado ao Umbrel", file=sys.stderr)
    print(texto)
    print("[atualizar_rede] %d dispositivos (gerado em %s)"
          % (len(dados["dispositivos"]), dados["gerado_em"]), file=sys.stderr)


if __name__ == "__main__":
    main()
