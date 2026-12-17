import json
from pathlib import Path

from cryptography.fernet import Fernet

from .model_catalog import compatibility, migrate


class Vault:
    def __init__(self, store):
        self.store = store
        path = store.config.data / 'vault.key'
        if not path.exists():
            with path.open('xb') as output:
                output.write(Fernet.generate_key())
            path.chmod(0o600)
        self.cipher = Fernet(path.read_bytes())
        source = store.config.runtime.get('providerFile')
        with store.transaction() as db:
            rows = db.execute('SELECT owner, encrypted FROM vault').fetchall()
            for row in rows:
                original = json.loads(self.cipher.decrypt(row['encrypted']))
                document = migrate(original, store.config.runtime)
                if document is not original:
                    self.save_catalog(row['owner'], document, db)
            if source and not any(row['owner'] == 'owner' for row in rows):
                self.save('owner', json.loads(Path(source).read_text(encoding='utf-8-sig')), db)

    def read(self, owner, db=None):
        return compatibility(self.catalog(owner, db))

    def catalog(self, owner, db=None):
        if db is None:
            with self.store.connect() as connection:
                return self.catalog(owner, connection)
        row = db.execute('SELECT encrypted FROM vault WHERE owner=?', (owner,)).fetchone()
        data = json.loads(self.cipher.decrypt(row['encrypted'])) if row else {}
        return migrate(data, self.store.config.runtime)

    def save(self, owner, settings, db=None):
        self.save_catalog(owner, migrate(settings, self.store.config.runtime), db)

    def save_catalog(self, owner, document, db=None):
        if db is None:
            with self.store.connect() as connection:
                return self.save_catalog(owner, document, connection)
        previous = db.execute('SELECT encrypted FROM vault WHERE owner=?', (owner,)).fetchone()
        previous_revision = json.loads(self.cipher.decrypt(previous['encrypted'])).get('revision', 0) if previous else 0
        document['revision'] = max(document.get('revision', 0), previous_revision) + 1
        encrypted = self.cipher.encrypt(json.dumps(document, ensure_ascii=False, allow_nan=False).encode())
        db.execute('INSERT INTO vault VALUES(?,?) ON CONFLICT(owner) DO UPDATE SET encrypted=excluded.encrypted', (owner, encrypted))

    def redact(self, owner, text):
        document = self.catalog(owner)
        keys = [record.get('key') for record in document['providers'].values()]
        keys.extend(value for field, value in document['legacy'].items() if field.endswith('Key'))
        for value in sorted({key for key in keys if isinstance(key, str) and key}, key=len, reverse=True):
            text = text.replace(value, '[ключ скрыт]')
        return text[:2000]
