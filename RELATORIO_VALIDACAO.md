# Relatório Final de Validação — JARVIS (Visão Híbrida)

**Data da validação:** 2026-12-29  
**Ambiente de execução:** `Linux 4.19.0-gvisor x64` · `Node v22.24.0` · `Python 3.11.2` · `4 CPUs` · `4096 MB RAM` (`3622 MB` livres no diagnóstico)  
**Windows real neste ambiente?** **NÃO** (`isRealWindows: false`)

> **Aviso de integridade:** Nenhum teste abaixo executado em Linux/Node ou com *fixtures* foi classificado como teste real de Windows 10. Não se declara 100% de compatibilidade com Windows 10 sem execução física naquele sistema.

---

## 1. Diagnóstico Automático de Camadas (`npm run diagnose`)

Resultado gravado em `diagnostico_visao_hibrida.json` (sem exposição de segredos):

| Camada | Tipo | Status neste ambiente Linux | Detalhe |
| --- | --- | --- | --- |
| `agent-desktop` | Opcional | **AUSENTE** | Binário não instalado |
| `Playwright` | Opcional | **AUSENTE** | Não instalado em Node nem Python |
| `pywinauto` / `uiautomation` | Opcional (fallback UIA) | **AUSENTE** | Módulos Python não instalados |
| `Tesseract OCR` | Opcional (camada local) | **AUSENTE** | Binário não instalado |
| `Ollama / Moondream` | Opcional experimental (sob demanda) | **AUSENTE** | Não detectado em `http://127.0.0.1:11434` |
| `GEMINI_API_KEY` | API paga/nuvem (último recurso) | **AUSENTE** | Não configurada no ambiente |
| `OPENROUTER_API_KEY` | API paga/nuvem (último recurso) | **AUSENTE** | Não configurada no ambiente |

---

## 2. Testes APROVADOS (25/25 neste ambiente Linux/Node)

### A. Runtime Linux/Node & Segurança (`linux_node_runtime`)
1. `/api/health` responde `200 OK`.
2. `/api/hybrid-vision/status` responde `200 OK`.
3. Proteção CSRF retorna `401` sem token válido.
4. Redação de segredos e CPF validada.
5. Parser de parada de emergência (*emergency stop*) validado.
6. **Trava 1 — Exclusão (`file_delete`)**: ação bloqueada exigindo confirmação.
7. **Trava 2 — Finanças (`financial_transactions`)**: ação bloqueada exigindo confirmação.
8. **Trava 3 — Configurações críticas do Windows (`system_settings`)**: ação bloqueada exigindo confirmação.
9. **Trava 4a — Envio externo não ditado literalmente (`external_send_message`)**: ação bloqueada exigindo confirmação.
10. **Trava 4b — Envio externo ditado literalmente (texto entre aspas)**: permitido (`null`).

### B. Funcionalidades Legadas Migradas (`linux_node_runtime`)
11. Permissões (`17` itens cadastrados e consultáveis).
12. Memória (deduplicação ativa: `dedup=true`, `found=1`).
13. ToolLab (execução isolada `stdout=5` e bloqueio de `os.remove`).
14. Autonomia (`steps=3`, pausa funcional).
15. SelfManager (`stages=4`, backup e restauração funcionais).

### C. Pipeline da Visão Híbrida (`fixture_pipeline_test` — NÃO é automação real de Windows)
16. Cenário **YouTube** aprovado via fixture.
17. Cenário **Tela cheia** aprovado via fixture.
18. Cenário **Fechamento de janela** aprovado via `agent_desktop_uia` (fixture).
19. Cenário **Abas** aprovado via fixture.
20. Cenário **Diálogo** com renovação automática de referência expirada (`staleRef=true`).
21. Cenário **Campo de texto** com fallback para `pywinauto_uia` (fixture).
22. **Cache de snapshots**: acerto confirmado (`cacheHit=true`).
23. **Escalonamento para nuvem somente após falha local**: `cloudCalls=1` apenas no caso sem resolução local.
24. **Backup e rollback**: configuração restaurada (`moondreamEnabled: true -> false`, `cacheTtlMs: 5000 -> 12000`).
25. **Segurança semântica**: referência crua `@e1` rejeitada e clique cego bloqueado (`blindClickBlocked=true`).

---

## 3. Testes REPROVADOS

- **0** testes reprovados entre os 25 executados em Linux/Node/fixtures.

---

## 4. Testes NÃO EXECUTADOS (Requerem Windows 10 real e/ou chaves de API)

- Execução real do `agent-desktop` lendo árvores UI Automation de janelas nativas do Windows 10.
- Automação real com **Playwright** em navegador Chromium desktop (YouTube, abas, tela cheia).
- Fallback real com **`pywinauto` / `uiautomation`** no Windows 10.
- OCR local real com **Tesseract** (`por+eng`).
- Inferência real sob demanda com **Ollama / Moondream** (`keep_alive: "0"`).
- Chamadas reais às APIs **Gemini** e **OpenRouter** (chaves não configuradas neste ambiente).
- Teste de compatibilidade com a entrada antiga `jarvis_chrome_agent.py` (arquivo ausente neste workspace migrado).

---

## 5. Métricas Medidas (ambiente Linux/Node + fixtures)

| Métrica | Valor medido | Observação |
| --- | --- | --- |
| CPU (user / sys) | `10 ms` / `0 ms` | Execução da suíte no Node |
| RAM RSS do processo | `152.2 MB` | Servidor Node/Express |
| RAM Heap | `9.3 MB` | Heap V8 |
| RAM livre do sistema | `3617 MB` | Container 4096 MB |
| RAM residente do Moondream | `0 MB` | Não carregado permanentemente |
| Latência média (fixtures) | `0.37 ms` | Pipeline lógico sem I/O real de UIA/OCR |
| Taxa de acerto do cache | `100%` (`1 hit / 0 misses`) | Teste direcionado de leitura repetida |
| Chamadas cloud (baseline antes) | `18` | Modelo de referência do cenário de teste |
| Chamadas cloud (híbrido depois) | `1` | Apenas quando camadas locais falharam |
| Chamadas evitadas | `17` (`94%` estimado) | Valor válido **apenas** para a carga de fixtures; economia real depende de acessibilidade UIA/DOM no Windows |

---

## 6. Dependências e Instruções de Instalação

### Núcleo Web / Node (`package.json`)
- `@google/genai@^3.12.0`
- `express@^5.3.0`
- `typescript@^7.1.2`
- `@types/express@^5.0.6`
- `@types/node@^26.6.12`

### Scripts npm
- `npm run dev` — inicia o servidor (`node server.ts`, porta padrão `3000`)
- `npm run build` / `npm run lint` — verificação TypeScript (`tsc --noEmit`)
- `npm run diagnose` — executa `scripts/diagnosticar_visao_hibrida.mjs` e atualiza `diagnostico_visao_hibrida.json`
- `npm start` — inicia o servidor em produção (`node server.ts`)

Para instalação passo a passo no Windows 10 (incluindo camadas opcionais `agent-desktop`, Playwright, `pywinauto`/`uiautomation`, Tesseract OCR e Ollama/Moondream), consulte **`INSTALACAO_WINDOWS_10.md`**.

---

## 7. Conteúdo do Pacote ZIP

Excluídos automaticamente: `node_modules/`, `.git/`, arquivos `*.zip` e `*.sha256`.  
Arquivos incluídos:
- `.env.example`
- `INSTALACAO_WINDOWS_10.md`
- `LEIA-ME.txt`
- `RELATORIO_VALIDACAO.md`
- `bun.lock`
- `diagnostico_visao_hibrida.json`
- `metadata.json`
- `package.json`
- `public/index.html`
- `scripts/diagnosticar_visao_hibrida.mjs`
- `server.ts`
- `server/ai.ts`
- `server/hybrid-vision.ts`
- `server/state.ts`
- `tsconfig.json`

O hash SHA-256 oficial do pacote está gravado em `jarvis-visao-hibrida-atualizado.zip.sha256` (gerado após empacotamento para evitar auto-referência circular dentro do próprio ZIP).

---

## 8. Limitações Conhecidas

1. **Ausência de `jarvis_chrome_agent.py` e `jarvis_core/`**: durante a migração inicial do repositório GitHub para a arquitetura web Node.js/Express, os arquivos Python/Windows legados (`jarvis_chrome_agent.py`, `jarvis_core/`, `requirements_voz.txt` e scripts `.bat`/`.vbs`) foram removidos deste workspace. O código Python original permanece disponível no repositório GitHub de origem (`ratatouille-STARK/jarvis-voz-local--12-`). Portanto, **este ZIP não preserva nem garante compatibilidade binária direta com `jarvis_chrome_agent.py`**.
2. **Sem execução nativa em Windows 10**: todas as camadas de automação física (UIA, Chromium desktop, OCR em tela real e Ollama/Moondream) ainda precisam ser validadas em máquina Windows 10 real executando `npm run diagnose` e os testes de cenário.
3. **Persistência em memória**: no runtime web atual, memória, permissões, backups e métricas ficam em memória e são resetados ao reiniciar o servidor.
4. **Recursos de hardware desktop**: microfone local (`sounddevice`) e bandeja do sistema (`pystray`) não estão disponíveis na versão web em nuvem.
5. **Chaves de API ausentes no ambiente de teste**: o bloqueio/escalonamento foi comprovado no pipeline lógico, mas não houve chamada HTTP faturável real a Gemini ou OpenRouter neste container.
