# Instalação e Validação no Windows 10 — JARVIS (Visão Híbrida)

Este pacote contém a versão **web / Node.js 22 (Express + TypeScript)** do Jarvis com a nova arquitetura de **Visão Híbrida** (`vercel-labs/agent-desktop` UIA + Playwright DOM + fallback `pywinauto`/`uiautomation` + Tesseract OCR + Moondream sob demanda + Gemini/OpenRouter).

> **Aviso de compatibilidade honesto:** a entrada Python antiga (`jarvis_chrome_agent.py`, `jarvis_core/`, `requirements_voz.txt` e scripts `.bat`/`.vbs`) **não está incluída neste workspace** porque foi removida na migração inicial do repositório GitHub para Node.js. Se você precisar do launcher legado em Python, mantenha-o a partir do repositório original `ratatouille-STARK/jarvis-voz-local--12-`.

---

## 1. Requisitos Obrigatórios

- **Windows 10 (64-bit)**
- **Node.js 22.x LTS** (https://nodejs.org/) — necessário para executar `server.ts` diretamente e rodar `npm run dev`.
- Dependências Node.js do projeto (`express`, `@google/genai`, `typescript`, `@types/node`, `@types/express`):
  ```powershell
  npm install
  ```

---

## 2. Configurar Variáveis de Ambiente (`.env`)

1. Copie `.env.example` para `.env`:
   ```powershell
   Copy-Item .env.example .env
   ```
2. Preencha apenas as chaves que desejar (ambas são opcionais para iniciar, mas pelo menos uma é necessária para respostas de IA):
   ```env
   GEMINI_API_KEY=sua_chave_aqui
   OPENROUTER_API_KEY=sua_chave_opcional_aqui
   PORT=3000
   JARVIS_OLLAMA_URL=http://127.0.0.1:11434
   ```

---

## 3. Dependências Opcionais das Camadas de Visão Híbrida

Nenhuma camada abaixo é obrigatória para o Jarvis iniciar. Instale apenas as que você quiser ativar no Windows 10:

### Camada 1 (Windows nativo): `vercel-labs/agent-desktop`
- Repositório oficial: https://github.com/vercel-labs/agent-desktop
- Instalação recomendada no Windows 10 (após ter Node.js / Cargo conforme instruções oficiais do repo):
  ```powershell
  npm install -g @vercel-labs/agent-desktop
  agent-desktop --version
  ```
- Teste rápido no Windows 10:
  ```powershell
  agent-desktop snapshot --app Notepad -i
  ```

### Camada 1 (Web): Playwright
```powershell
npm install -D playwright
npx playwright install chromium
```
*(ou em Python: `pip install playwright && python -m playwright install chromium`)*

### Camada 2 (Fallback Windows UIA): `pywinauto` / `uiautomation`
```powershell
pip install pywinauto uiautomation
```

### Camada 3 (OCR local offline): Tesseract OCR
- Baixe o instalador UB-Mannheim para Windows 10: https://github.com/UB-Mannheim/tesseract/wiki
- Marque o pacote de idioma **Portuguese (`por`)** na instalação e adicione `C:\Program Files\Tesseract-OCR` ao `PATH`.
- Confirme no PowerShell:
  ```powershell
  tesseract --version
  ```

### Camada 4 (Experimental sob demanda): Ollama + Moondream
- **Não** permanece carregado na RAM (o Jarvis usa `keep_alive: "0"` e deixa o toggle desativado por padrão).
- Instale apenas se desejar testar:
  ```powershell
  ollama pull moondream
  ```

---

## 4. Rodar Diagnóstico Automático no Windows 10

Execute na pasta do projeto:
```powershell
npm run diagnose
```
Isso detecta automaticamente `agent-desktop`, Playwright, `pywinauto`/`uiautomation`, Tesseract, Ollama/Moondream e status das chaves `GEMINI_API_KEY`/`OPENROUTER_API_KEY` (sem exibir segredos), salvando o resultado em `diagnostico_visao_hibrida.json`.

---

## 5. Iniciar e Validar

```powershell
npm run build
npm run dev
```
Abra `http://localhost:3000` no navegador e acesse a aba **Visão Híbrida**:
- Clique em **Detectar binários** para atualizar o status local.
- Clique em **Testar 6 cenários** para validar YouTube, tela cheia, fechamento de janelas, abas, diálogos (`STALE_REF` + auto-refresh) e campo de texto (fallback `pywinauto`).
- Use **Backup** / **Rollback** para reverter qualquer alteração de configuração.

---

## 6. Limitações Conhecidas

- **Execução nativa Windows:** este build web/Node.js gerencia o pipeline, cache, métricas, parser JSON v2.7 do `agent-desktop`, verificações pós-ação e APIs; a execução física de UI Automation / `SendInput` / Playwright desktop ainda precisa ser conectada e validada em um desktop **Windows 10 real**.
- **Persistência:** memória, permissões, backups e métricas desta versão web ficam **em memória** (reiniciar o processo limpa o estado da sessão).
- **Áudio / Bandeja do sistema:** captura de microfone local (`sounddevice`) e ícone na bandeja (`pystray`) não existem no runtime web Node.js.
- **Moondream local:** mantido como alternativa experimental sob demanda, desativado por padrão para não consumir RAM nem exigir download pesado.
