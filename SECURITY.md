# Security

SPOOK e um kit pessoal de pentest: hub/relay, app Android, agente no Termux e
overlay no Arch. Este documento descreve o modelo de confianca e como reportar
falhas.

## Reportar

Abra um **GitHub Security Advisory** privado (aba *Security* do repositorio).
Nao abra issue publica para falhas exploraveis. Inclua versao/commit, passos de
reproducao e impacto esperado.

## Modelo de confianca

| Componente | Onde roda | Confianca |
|---|---|---|
| Relay/hub (Flask + SocketIO) | Umbrel (primario), Oracle (reserva) | Fronteira: alcancavel pela tailnet |
| App Android | Celular | Confiavel: guarda token e chave em EncryptedSharedPreferences/Keystore |
| Agente de scans | Termux no celular | Executa comandos; escuta **so em loopback** de proposito |
| Overlay/RADAR | Arch | Confiavel: usa a API do dashboard e o hub |

Premissas: a tailnet e privada; o token de sessao e o portao compartilhado; o
modelo de IA e **nao confiavel** (sua saida e dado, nunca comando).

## O que e imposto no codigo

- Token obrigatorio nos namespaces do relay, no `/ia` e nas rotas de midia,
  leitura e PAD; comparacao em tempo constante (`hmac.compare_digest`).
- CORS restrito as origens configuradas (`SPOOK_CORS_ORIGINS`), nunca `*`.
- Rate limit por conexao no `/ia`.
- Acoes da IA passam por allowlist; comandos destrutivos sao bloqueados no
  relay **e** no Arch; scans so contra IP privado/tailnet (+ `SPOOK_SCAN_ALLOWLIST`);
  argumentos do nmap passam por allowlist.
- Resultado de scan volta ao modelo delimitado como **dado nao confiavel**
  (`<resultado_ferramenta>`), mitigando prompt injection indireto.
- Enderecos e segredos ficam fora do repositorio (`~/.config/spook/hosts.json`,
  `.env`, `local.properties`).
- CI roda pytest, compilacao, ruff e gitleaks.

## Limitacoes conhecidas

- Token unico e compartilhado entre dispositivos; tokens por dispositivo com
  revogacao/rotacao ainda nao existem. Se o token vazar, **gire-o**.
- Prompt injection e risco residual: o modelo pode ser induzido por banners ou
  HTML de um alvo, mesmo com delimitacao.
- O agente executa comandos arbitrarios quando recebe o token; por isso nao
  deve ser exposto fora do loopback sem tunel autenticado.
- Repositorios publicos: nunca commite token, chave ou IP publico. O historico
  passa por gitleaks no CI.
