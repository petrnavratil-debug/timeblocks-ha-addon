# TimeBlocks – Jednoduché časové automatizace pro Home Assistant

Home Assistant add-on, který umožňuje **rychle a vizuálně nastavovat automatizace „od kdy do kdy“** pomocí interaktivních časových bločků na 24hodinové ose (nebo klasického formuláře Od / Do), včetně řízení podle **teploty**, **východu/západu slunce** a **podmínek entit**.

[![Přidat repozitář do Home Assistantu](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fpetrnavratil-debug%2Ftimeblocks-ha-addon)

## Hlavní funkce

- **Vizuální 24h časová osa (řádková, bez překrývání):**
  - Tažením myší po ose vytvoříš nový časový bloček, posuneš ho nebo roztáhneš jeho okraje po 15 minutách.
  - Přesný formulář `Od` / `Do` po minutách, dny v týdnu (`Po–Ne`), duplikování i dočasné vypnutí jednotlivého bločku.
- **Řízení podle času i teploty:**
  - Volitelná podmínka teplotního senzoru nebo termostatu (`<` pro topení, `>` pro chlazení/větrání) s nastavitelnou **hysterezí (°C)**.
- **Východ a západ slunce (`sun.sun`):**
  - Začátek nebo konec bločku lze navázat na východ/západ slunce včetně posunu v minutách (např. *západ slunce −15 min*).
- **Podmínka entity („Jen když…“):**
  - Bloček sepne jen při splnění stavu vybrané entity (např. zavřené okno, někdo doma, nízký tarif HDO).
- **Jednorázový „⚡ Boost 1h“:**
  - Okamžité sepnutí mimo rozvrh s odpočtem a automatickým návratem do plánu.
- **Přátelské ovládání parametrů:**
  - Posuvníky pro jas světel, polohu žaluzií, teplotu termostatu nebo rychlost ventilátoru bez nutnosti psát JSON.
- **Podpora přechodu přes půlnoc & HA Ingress & YAML export:**
  - Plná integrace v postranním panelu HA a možnost kdykoliv vyexportovat plán do nativního HA YAML.

## Instalace do Home Assistantu z GitHubu

### Varianta A – Veřejný repozitář (nejjednodušší)
1. Klikni na tlačítko **Přidat repozitář do Home Assistantu** výše (nebo v HA otevři **Nastavení → Doplňky → Obchod s doplňky → `⋮` → Repozitáře** a vlož `https://github.com/petrnavratil-debug/timeblocks-ha-addon`).
2. Najdi **TimeBlocks – Časové bločky**, klikni na **Nainstalovat** a poté **Spustit**.
3. Zaškrtni **Zobrazit v postranním panelu**.

### Varianta B – Soukromý (Private) repozitář pro testování
Home Assistant neumí stáhnout soukromý repozitář bez přihlášení. Pro testování ze soukromého repozitáře použij jednu z možností:
1. **S GitHub tokenem (PAT):** Na GitHubu vygeneruj Fine-grained Personal Access Token (s právem *Contents: Read-only* pro tento repozitář) a v HA do Repozitářů vlož URL ve tvaru:
   ```
   https://<TVUJ_GITHUB_TOKEN>@github.com/petrnavratil-debug/timeblocks-ha-addon
   ```
2. **Nebo lokálně:** Zkopíruj složku `timeblocks/` do `/addons/local/timeblocks/` v Home Assistantu.

## Lokální spuštění a testování na Macu / PC

Bez Home Assistantu běží aplikace automaticky v **Demo režimu** s ukázkovými entitami a simulátorem teplot, nebo ji lze připojit ke skutečnému HA pomocí `HA_URL` a `HA_TOKEN`:

```bash
./run_local.sh
```

Aplikace poběží na `http://127.0.0.1:8099`.

Pro připojení k reálnému Home Assistantu z počítače:
```bash
HA_URL="http://homeassistant.local:8123" HA_TOKEN="tvuj_long_lived_token" ./run_local.sh
```
