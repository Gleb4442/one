# Как сделать репозиторий публичным

Репозиторий уже на GitHub, но **закрытый**: его видит только владелец. Всё ниже — для владельца, перед тем как открыть его всем.

## 1. Последняя проверка (2 минуты)

```bash
cd ~/DiskPulse
git pull
python3 scripts/privacy_check.py --authors   # должно быть «Privacy check passed»
```

Проверка смотрит каждый файл и каждый коммит: пути вида `/Users/<имя>`, почты, токены, ключи, картинки, сетевой код и слова из вашего личного списка `.git/info/privacy-denylist`. Этот список живёт только на вашем Mac и никогда не публикуется. Допишите туда всё, что не должно попасть в открытый доступ: имена, названия личных проектов.

## 2. Настройки GitHub-аккаунта (один раз)

GitHub → Settings → Emails:
- включить **Keep my email addresses private**;
- включить **Block command line pushes that expose my email**.

Тогда ни один коммит не покажет вашу личную почту. В этом репозитории коммиты и так идут от адреса `…@users.noreply.github.com`.

## 3. Открыть

Одна команда:

```bash
gh repo edit Gleb4442/diskpulse --visibility public --accept-visibility-change-consequences
```

Или в браузере: репозиторий → Settings → внизу **Danger Zone** → **Change visibility** → Public.

## 4. Сразу после

- Settings → Code security → включить **Private vulnerability reporting**: тогда о проблемах безопасности будут писать закрыто, как сказано в SECURITY.md.
- На главной странице репозитория → ⚙️ рядом с About → темы: `macos`, `menu-bar`, `disk-cleanup`, `swiftui`, `developer-tools`.

## 5. Первый релиз и сайт

1. Разовая настройка подписи и ключа обновлений — `docs/UPDATES.md` → «Releasing».
2. `python3 scripts/release.py build`, затем `python3 scripts/release.py publish`.
3. Homebrew: создать публичный репозиторий `Gleb4442/homebrew-tap` и положить туда `dist/<версия>/diskpulse.rb` как `Casks/diskpulse.rb`.
4. Сайт: в `sverkaus-website/diskpulse/index.html` поставить `"released": true`, `"repoPublic": true` (и `"repoPublic": true` в `help.html`, `privacy.html`), затем выложить сайт.

Подробно о том, что видит человек после скачивания, — `docs/DISTRIBUTION.md`.

## Если вы меняли визуал в других сессиях

Работайте в `~/DiskPulse` как обычно. Каждый коммит проверяется автоматически: если в него попадёт личное, коммит не пройдёт и покажет, что именно мешает. Перед публикацией просто отправьте изменения: `git push`.

Правила для агентов, которые меняют визуал, лежат в `CLAUDE.md`, и агенты читают его сами: менять только файлы оформления, не трогать движок, никакой сети, никаких личных данных и скриншотов.

## Скриншот для README (по желанию)

Скриншот с вашего Mac покажет ваши вкладки, процессы и пути. Если захотите добавить картинку, проверьте её глазами и положите в `docs/images/`: в других местах картинки проверка не пропустит.
