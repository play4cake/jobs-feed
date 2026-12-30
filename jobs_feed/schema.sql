CREATE TABLE IF NOT EXISTS email_messages (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    mailbox TEXT NOT NULL,
    uid_validity BIGINT NOT NULL CHECK (uid_validity >= 0),
    uid BIGINT NOT NULL CHECK (uid > 0),
    message_id TEXT,
    source TEXT CHECK (source IS NULL OR source IN ('hh.ru', 'avito.ru')),
    sender TEXT,
    subject TEXT,
    parse_status TEXT NOT NULL CHECK (
        parse_status IN ('parsed', 'no_vacancies', 'unrecognized', 'unsupported', 'error', 'ignored', 'notice')
    ),
    -- EN: 2026-12-09: ignored = an hh.ru/Avito e-mail that is not a vacancy mailing (by subject) - not parsed, stays in the inbox.
    -- RU: 2026-12-09: ignored = письмо hh.ru/Avito, но не рассылка вакансий (по теме) - не разбирается, остаётся во входящих.
    parse_error TEXT,
    stored_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (mailbox, uid_validity, uid)
);

-- EN: 2026-12-24: notice = an hh.ru notification (resume views, invitation, rejection, chat) - a separate alert.
--   notice_state is the queue of that alert (NULL for other e-mails). The alert is built from raw_emails when it is sent.
-- RU: 2026-12-24: notice = уведомление hh.ru (просмотры резюме, приглашение, отказ, чат) - отдельный алерт.
--   notice_state - очередь этого алерта (NULL у остальных писем). Алерт собирается из raw_emails при отправке.
ALTER TABLE email_messages ADD COLUMN IF NOT EXISTS notice_state TEXT
    CHECK (notice_state IS NULL OR notice_state IN ('pending', 'sent', 'skipped'));
ALTER TABLE email_messages DROP CONSTRAINT IF EXISTS email_messages_parse_status_check;
ALTER TABLE email_messages ADD CONSTRAINT email_messages_parse_status_check CHECK (
    parse_status IN ('parsed', 'no_vacancies', 'unrecognized', 'unsupported', 'error', 'ignored', 'notice')
);
CREATE INDEX IF NOT EXISTS email_messages_notice_pending_idx ON email_messages (id) WHERE notice_state = 'pending';
-- EN: notification details (JSON: kind, number of views, companies, vacancy) for the weekly hh summary:
--   the e-mail copy lives 7 days, and the summary needs data for the whole week.
-- RU: Детали уведомления (JSON: вид, число просмотров, компании, вакансия) - для недельной сводки hh:
--   копия письма живёт 7 дней, а сводке нужны данные за всю неделю.
ALTER TABLE email_messages ADD COLUMN IF NOT EXISTS notice_data TEXT;

CREATE TABLE IF NOT EXISTS raw_emails (
    email_id BIGINT PRIMARY KEY REFERENCES email_messages(id) ON DELETE CASCADE,
    raw_content BYTEA NOT NULL,
    stored_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS raw_emails_stored_at_idx ON raw_emails (stored_at);

CREATE TABLE IF NOT EXISTS vacancies (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    dedupe_key TEXT NOT NULL UNIQUE,
    source TEXT NOT NULL CHECK (source IN ('hh.ru', 'avito.ru')),
    source_id TEXT,
    title TEXT NOT NULL,
    company TEXT,
    salary TEXT,
    city TEXT,
    location TEXT,
    url TEXT,
    link_kind TEXT NOT NULL CHECK (link_kind IN ('vacancy', 'search', 'none')),
    email_date TIMESTAMPTZ,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    -- EN: 2026-12-09: alert queue. pending = waiting to be sent to Telegram,
    --   sent = sent, skipped = not sent (history import, filter).
    -- RU: 2026-12-09: очередь алертов. pending = ждёт отправки в Telegram,
    --   sent = отправлена, skipped = не отправляется (исторический импорт, фильтр).
    alert_state TEXT NOT NULL DEFAULT 'pending' CHECK (alert_state IN ('new', 'pending', 'sent', 'skipped')),
    alert_note TEXT,
    alert_changed_at TIMESTAMPTZ
);

-- EN: 2026-12-24: new = waiting for the filter process (stop words), the filter moves it to pending or skipped.
--   card_text is the card text from the e-mail, the filter looks for stop words in it.
-- RU: 2026-12-24: new = ждёт процесса-фильтра (стоп-слова), фильтр переводит в pending или skipped.
--   card_text - текст карточки из письма, по нему фильтр ищет стоп-слова.
ALTER TABLE vacancies DROP CONSTRAINT IF EXISTS vacancies_alert_state_check;
ALTER TABLE vacancies ADD CONSTRAINT vacancies_alert_state_check
    CHECK (alert_state IN ('new', 'pending', 'sent', 'skipped'));
ALTER TABLE vacancies ADD COLUMN IF NOT EXISTS card_text TEXT;
CREATE INDEX IF NOT EXISTS vacancies_new_idx ON vacancies (id) WHERE alert_state = 'new';
CREATE INDEX IF NOT EXISTS vacancies_first_seen_idx ON vacancies (first_seen_at);

-- EN: 2026-12-24 (1.2.0): key for merging by title (models.title_key): identical titles
--   in different cities/addresses are sent once.
-- RU: 2026-12-24 (1.2.0): ключ склейки по названию (models.title_key): одинаковые названия
--   в разных городах/адресах отправляются один раз.
ALTER TABLE vacancies ADD COLUMN IF NOT EXISTS title_key TEXT;

CREATE INDEX IF NOT EXISTS vacancies_title_key_idx ON vacancies (title_key);

CREATE INDEX IF NOT EXISTS vacancies_source_id_idx ON vacancies (source, source_id);

CREATE INDEX IF NOT EXISTS vacancies_alert_pending_idx ON vacancies (id) WHERE alert_state = 'pending';

CREATE TABLE IF NOT EXISTS email_vacancies (
    email_id BIGINT NOT NULL REFERENCES email_messages(id) ON DELETE CASCADE,
    vacancy_id BIGINT NOT NULL REFERENCES vacancies(id) ON DELETE CASCADE,
    PRIMARY KEY (email_id, vacancy_id)
);

-- EN: 2026-12-09: service state. history_import_done = the first pass (history import,
--   without alerts) is fully finished. Until the mark is set, all e-mails are saved with notify=False.
-- RU: 2026-12-09: состояние сервиса. history_import_done = первый проход (исторический импорт,
--   без алертов) завершён целиком. Пока отметки нет, все письма сохраняются с notify=False.
CREATE TABLE IF NOT EXISTS service_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    changed_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- EN: 2026-12-24 (1.2.0): titles an alert has already been sent for (or that came with the history import).
--   priority = the vacancy sent was from PRIORITY_CITY. If a vacancy from another city was sent earlier
--   and one with the same title then comes from the priority city, it is sent once and priority becomes true.
-- RU: 2026-12-24 (1.2.0): названия, по которым уже ушёл алерт (или пришли при историческом импорте).
--   priority = отправлена вакансия из PRIORITY_CITY. Если раньше ушла вакансия из другого города,
--   а потом пришла из приоритетного с тем же названием - она отправляется один раз и priority станет true.
CREATE TABLE IF NOT EXISTS sent_titles (
    title_key TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    vacancy_id BIGINT REFERENCES vacancies(id) ON DELETE SET NULL,
    city TEXT,
    priority BOOLEAN NOT NULL DEFAULT FALSE,
    first_sent_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_sent_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
