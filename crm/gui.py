from __future__ import annotations
import sys
import time
from datetime import datetime
from pathlib import Path
from PySide6.QtCore import QObject, QRunnable, QThreadPool, QTimer, QSettings, Qt, Signal, Slot
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QComboBox, QFileDialog, QTableWidget, QTableWidgetItem,
    QPlainTextEdit, QSplitter, QMessageBox, QHeaderView, QSpinBox, QCheckBox, QAbstractItemView, QProgressBar)
from . import core

TEXT = {
 'title': ('Codex Recovery Manager', 'Codex Recovery Manager'),
 'subtitle': ('LOCAL SESSION ARCHIVE  /  v0.2.1', 'ЛОКАЛЬНЫЙ АРХИВ СЕССИЙ  /  v0.2.1'),
 'home': ('Codex data folder', 'Папка данных Codex'), 'browse': ('Browse…', 'Обзор…'),
 'search': ('Search titles, messages, project paths…', 'Поиск по названиям, сообщениям, путям…'),
 'scan': ('Scan / search', 'Сканировать / искать'), 'backup': ('Create backup', 'Создать копию'),
 'verify': ('Verify backup', 'Проверить копию'), 'restore': ('Restore to new folder', 'Восстановить в новую папку'),
 'export_md': ('Export Markdown', 'Экспорт Markdown'), 'export_json': ('Export JSON', 'Экспорт JSON'),
 'backup_dir': ('Backup destination', 'Папка резервных копий'), 'schedule': ('Auto backup while app is open (minutes)', 'Автокопирование, пока программа открыта (мин.)'),
 'ready': ('Choose a Codex folder and scan. No data leaves this computer.', 'Выберите папку Codex и запустите поиск. Данные не отправляются в сеть.'),
 'busy': ('Working…', 'Выполняется…'), 'done': ('Done', 'Готово'), 'error': ('Operation failed', 'Ошибка операции'),
 'columns': (['Session', 'Date', 'Project', 'Preview status'], ['Сессия', 'Дата', 'Проект', 'Статус просмотра']),
 'choose': ('Choose folder', 'Выберите папку'), 'open': ('Select a session to read it.', 'Выберите сессию для просмотра.'),
 'close_codex': ('For a consistent backup, close Codex first. Only session data is copied; credentials and configuration are excluded. Continue?', 'Для согласованной копии закройте Codex. Копируются только данные сессий, без авторизации и настроек. Продолжить?'),
 'restore_hint': ('Choose a parent folder. A NEW directory will be created inside it. Existing Codex data will not be overwritten.', 'Выберите родительскую папку. Внутри будет создана НОВАЯ папка. Существующие данные Codex не будут перезаписаны.'),
 'schedule_hint': ('Automatic copies run only while this app is open. Close Codex for consistent backups. No automatic deletion; monitor free disk space.', 'Автокопии создаются только пока программа открыта. Для согласованности закройте Codex. Автоудаления нет; следите за местом на диске.'),
 'count': ('Sessions found: ', 'Найдено сессий: '), 'valid': ('Verified files: ', 'Проверено файлов: '),
 'no_dest': ('Select a backup destination first.', 'Сначала выберите папку резервных копий.'),
 'no_home': ('Select an existing Codex data folder.', 'Выберите существующую папку данных Codex.'),
}

class Signals(QObject):
    progress = Signal(str, int, int, str)
    success = Signal(object)
    failure = Signal(str)
    finished = Signal()

class Job(QRunnable):
    def __init__(self, fn):
        super().__init__(); self.fn = fn; self.signals = Signals(); self.last_progress = 0
    def report(self, stage, done, total, name):
        now = time.monotonic()
        if now-self.last_progress >= .15 or done == total:
            self.last_progress = now
            self.signals.progress.emit(stage, int(min(1000, done*1000/max(total,1))), 1000, name)
    @Slot()
    def run(self):
        try: self.signals.success.emit(self.fn())
        except Exception as e: self.signals.failure.emit(f'{type(e).__name__}: {e}')
        finally: self.signals.finished.emit()

class Window(QMainWindow):
    def __init__(self):
        super().__init__(); self.lang = 1; self.rows = []; self.current = None; self.busy = False
        self.pool = QThreadPool(self); self.pool.setMaxThreadCount(1); self.job = None; self.settings = QSettings("CRM", "CodexRecoveryManager")
        self.setWindowTitle('Codex Recovery Manager'); self.resize(1240, 790); self.setMinimumSize(780, 560)
        widget = QWidget(); self.setCentralWidget(widget); layout = QVBoxLayout(widget); layout.setContentsMargins(22, 18, 22, 18); layout.setSpacing(12)
        head = QHBoxLayout(); title = QLabel('Codex Recovery Manager'); title.setObjectName('hero'); head.addWidget(title); head.addStretch()
        self.language = QComboBox(); self.language.addItems(['English', 'Русский']); self.language.setCurrentIndex(1); head.addWidget(self.language); layout.addLayout(head)
        self.subtitle = QLabel(); self.subtitle.setObjectName('muted'); layout.addWidget(self.subtitle)
        self.home_label = QLabel(); layout.addWidget(self.home_label)
        home_row = QHBoxLayout(); self.home = QComboBox(); self.home.setEditable(True); self.home.addItems([str(p) for p in core.discover()]); home_row.addWidget(self.home, 1)
        self.browse = QPushButton(); home_row.addWidget(self.browse); layout.addLayout(home_row)
        search_row = QHBoxLayout(); self.search = QLineEdit(); self.scan_btn = QPushButton(); self.scan_btn.setObjectName('primary'); search_row.addWidget(self.search, 1); search_row.addWidget(self.scan_btn); layout.addLayout(search_row)
        tools = QHBoxLayout(); self.backup_btn = QPushButton(); self.verify_btn = QPushButton(); self.restore_btn = QPushButton()
        for b in (self.backup_btn, self.verify_btn, self.restore_btn): tools.addWidget(b)
        tools.addStretch(); layout.addLayout(tools)
        self.hide_service = QCheckBox(); self.hide_service.setChecked(False); layout.addWidget(self.hide_service)
        self.visible_rows = []
        self.hide_service.toggled.connect(lambda _: self.show_rows(self.rows))
        split = QSplitter(Qt.Orientation.Horizontal); self.table = QTableWidget(0, 4); self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows); self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection); self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide(); self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive); self.table.horizontalHeader().setStretchLastSection(True); self.table.setColumnWidth(0, 220); self.table.setColumnWidth(1, 120); self.table.setColumnWidth(2, 140)
        split.addWidget(self.table); self.viewer = QPlainTextEdit(); self.viewer.setReadOnly(True); split.addWidget(self.viewer); split.setSizes([650, 540]); layout.addWidget(split, 1)
        export = QHBoxLayout(); self.md = QPushButton(); self.json = QPushButton(); export.addStretch(); export.addWidget(self.md); export.addWidget(self.json); layout.addLayout(export)
        back = QHBoxLayout(); self.dest_label = QLabel(); self.dest = QLineEdit(str(Path.home() / 'CodexBackups')); self.dest_browse = QPushButton(); back.addWidget(self.dest_label); back.addWidget(self.dest, 1); back.addWidget(self.dest_browse); layout.addLayout(back)
        auto = QHBoxLayout(); self.schedule = QCheckBox(); self.minutes = QSpinBox(); self.minutes.setRange(5, 1440); self.minutes.setValue(60); auto.addWidget(self.schedule); auto.addWidget(self.minutes); auto.addStretch(); layout.addLayout(auto)
        self.progress = QProgressBar(); self.progress.hide(); layout.addWidget(self.progress)
        self.status = QLabel(); self.status.setWordWrap(True); self.status.setObjectName('muted'); layout.addWidget(self.status)
        self.timer = QTimer(self); self.timer.timeout.connect(self.auto_backup)
        self.language.currentIndexChanged.connect(self.translate); self.browse.clicked.connect(self.pick_home); self.dest_browse.clicked.connect(self.pick_dest)
        self.scan_btn.clicked.connect(self.scan); self.search.returnPressed.connect(self.scan); self.table.cellClicked.connect(self.read_row)
        self.backup_btn.clicked.connect(self.backup); self.verify_btn.clicked.connect(self.verify); self.restore_btn.clicked.connect(self.restore)
        self.md.clicked.connect(lambda: self.export('md')); self.json.clicked.connect(lambda: self.export('json'))
        self.schedule.toggled.connect(self.toggle_schedule); self.minutes.valueChanged.connect(self.update_timer); self.language.setCurrentIndex(int(self.settings.value('language',1))); self.home.setEditText(str(self.settings.value('home',self.home.currentText()))); self.dest.setText(str(self.settings.value('dest',self.dest.text()))); self.translate(self.language.currentIndex()); self.viewer.setPlaceholderText(self.t('open')); self.enable()
    def t(self, key): return TEXT[key][self.lang]
    def translate(self, lang):
        self.lang = lang
        for obj, key in [(self.subtitle,'subtitle'),(self.home_label,'home'),(self.browse,'browse'),(self.scan_btn,'scan'),(self.backup_btn,'backup'),(self.verify_btn,'verify'),(self.restore_btn,'restore'),(self.md,'export_md'),(self.json,'export_json'),(self.dest_label,'backup_dir'),(self.dest_browse,'browse'),(self.schedule,'schedule')]: obj.setText(self.t(key))
        self.hide_service.setText('Скрыть служебные проверки Codex' if self.lang else 'Hide internal Codex reviews')
        if self.rows: self.show_rows(self.rows)
        self.table.setHorizontalHeaderLabels(self.t('columns')); self.search.setPlaceholderText(self.t('search')); self.viewer.setPlaceholderText(self.t('open'))
        if not self.busy: self.status.setText(self.t('ready'))
    def enable(self):
        for obj in (self.home,self.browse,self.search,self.scan_btn,self.backup_btn,self.verify_btn,self.restore_btn,self.table,self.dest,self.dest_browse,self.schedule,self.minutes,self.hide_service): obj.setEnabled(not self.busy)
        for obj in (self.md,self.json): obj.setEnabled(not self.busy and self.current is not None)
    def fail(self, text):
        self.status.setText(text); QMessageBox.warning(self, self.t('error'), text)
    def start(self, fn, callback, quiet=False, progress=False):
        if self.busy: return
        self.busy = True; self.status.setText(self.t('busy')); self.enable(); self.job = Job(fn)
        if progress:
            job = self.job; job.fn = lambda: fn(job.report); self.progress.setRange(0,0); self.progress.show(); job.signals.progress.connect(self.show_progress)
        self.job.signals.success.connect(callback); self.job.signals.failure.connect(self.status.setText if quiet else self.fail); self.job.signals.finished.connect(self.finished); self.pool.start(self.job)
    def show_progress(self, stage, value, total, name):
        stages = {'scan': ('Scanning','Сканирование'), 'copy': ('Copying','Копирование'), 'verify': ('Verifying','Проверка')}
        self.progress.setRange(0,total); self.progress.setValue(value)
        self.status.setText(f'{stages[stage][self.lang]}: {name}')
    def finished(self): self.busy = False; self.job = None; self.progress.hide(); self.enable()
    def status_text(self,s):
        if not self.lang: return s.status
        labels = {'OK':'Прочитано','No readable messages':'Нет читаемых сообщений','Metadata only':'Только метаданные','Missing rollout file':'Файл сессии отсутствует','Empty file (0 bytes)':'Пустой файл (0 байт)','Partial preview':'Частичный просмотр','Internal review':'Служебная проверка','Compacted history':'Сжатый контекст','Compaction without readable text':'Сжатие без читаемого текста'}
        return labels.get(s.status, f'Повреждённых записей: {s.errors}' if s.errors and not s.issue else s.status)
    def local_date(self,stamp):
        try: return datetime.fromisoformat(stamp.replace('Z','+00:00')).astimezone().strftime('%d.%m.%Y %H:%M')
        except (ValueError,TypeError): return stamp[:16]
    def pick_home(self):
        p = QFileDialog.getExistingDirectory(self, self.t('choose'), self.home.currentText())
        if p: self.home.setEditText(p)
    def pick_dest(self):
        p = QFileDialog.getExistingDirectory(self, self.t('choose'), self.dest.text())
        if p: self.dest.setText(p)
    def root(self):
        p = self.home.currentText().strip()
        if not p or not Path(p).expanduser().is_dir(): self.fail(self.t('no_home')); return None
        return Path(p).expanduser()
    def scan(self):
        root = self.root()
        if root is None: return
        self.current = None; self.viewer.clear(); self.table.setRowCount(0); q = self.search.text(); self.start(lambda report: core.scan(root,q,report), self.show_rows, progress=True)
    def show_rows(self, rows):
        self.rows = rows; self.visible_rows = [s for s in rows if not (self.hide_service.isChecked() and s.service)]; self.table.setRowCount(len(self.visible_rows))
        self.current = None; self.viewer.clear(); self.enable()
        for i,s in enumerate(self.visible_rows):
            for j,value in enumerate((('Служебная проверка Codex' if self.lang and s.service else s.title),self.local_date(s.timestamp),s.cwd,self.status_text(s))):
                item = QTableWidgetItem(value); item.setToolTip(f'{s.title}\n{s.path}' if j==0 else value); self.table.setItem(i,j,item)
        self.status.setText(self.t('count')+str(len(rows))+(f' | {len(self.visible_rows)} '+('показано' if self.lang else 'shown') if len(self.visible_rows)!=len(rows) else ''))
    def read_row(self, row, col):
        if self.busy or not 0 <= row < len(self.visible_rows): return
        old = self.visible_rows[row]; self.current = None; self.viewer.clear()
        def load():
            if old.metadata_only: return old
            s = core.parse_session(old.path); s.title = old.title; s.id = s.id or old.id; s.cwd = s.cwd or old.cwd; return s
        self.start(load, self.show_session)
    def show_session(self,s):
        self.current = s
        info = f'{s.title}\n{s.path}\nID: {s.id}\n{self.status_text(s)}\n'
        info += (f'Размер: {s.size:,} байт | Записей: {s.records} | Ошибок: {s.errors} | Пропущено крупных записей: {s.skipped}' if self.lang else f'Size: {s.size:,} bytes | Records: {s.records} | Errors: {s.errors} | Oversized records skipped: {s.skipped}')
        if s.compactions: info += '\n'+(f'Записей сжатия: {s.compactions} | Зашифрованных элементов: {s.opaque_compactions}' if self.lang else f'Compaction records: {s.compactions} | Encrypted items: {s.opaque_compactions}')
        if s.service: info += '\n'+('Служебная сессия проверки действий Codex, не обычный чат.' if self.lang else 'Internal Codex approval review, not a regular chat.')
        if s.partial or s.skipped or s.checkpoint_partial: info += '\n'+('Просмотр и экспорт неполные; оригинальный файл не изменён.' if self.lang else 'Preview and export are incomplete; original file unchanged.')
        if not s.messages and s.kinds: info += '\n'+ '\n'.join(f'{k}: {v}' for k,v in sorted(s.kinds.items()))
        def render(messages):
            roles = {'user':'ВЫ','assistant':'CODEX','summary':'СВОДКА'} if self.lang else {'user':'USER','assistant':'CODEX','summary':'SUMMARY'}
            return '\n\n'.join(f'{roles.get(m.role,m.role)}  {self.local_date(m.timestamp)}\n{m.text}' for m in messages)
        text = info+'\n\n'+render(s.messages)
        if s.checkpoint_messages:
            text += '\n\n'+('--- СОХРАНЁННЫЙ СЖАТЫЙ КОНТЕКСТ (не полный исходный чат) ---' if self.lang else '--- SAVED COMPACTION CONTEXT (not the full original transcript) ---')+'\n'+self.local_date(s.checkpoint_at)+'\n\n'+render(s.checkpoint_messages)
        self.viewer.setPlainText(text); self.status.setText(self.status_text(s))

    def export(self,kind):
        if not self.current: return
        p,_ = QFileDialog.getSaveFileName(self, self.t('export_'+kind), f'session.{kind}', f'*.{kind}')
        if p:
            path = Path(p)
            if path.suffix.lower() != '.'+kind: path = path.with_suffix('.'+kind)
            s = self.current; self.start(lambda: core.export_session(s,path,kind), lambda _: self.status.setText(str(path)))
    def backup(self, automatic=False):
        if self.busy: return
        if automatic:
            value = self.home.currentText().strip(); root = Path(value).expanduser() if value else None
            if root is None or not root.is_dir(): self.status.setText(self.t('no_home')); return
        else: root = self.root()
        if root is None: return
        dest = self.dest.text().strip()
        if not dest:
            if automatic: self.status.setText(self.t('no_dest'))
            else: self.fail(self.t('no_dest'))
            return
        if not automatic and QMessageBox.question(self,self.t('backup'),self.t('close_codex')) != QMessageBox.StandardButton.Yes: return
        self.start(lambda report: core.snapshot(root,Path(dest).expanduser(),report), lambda p: self.status.setText(self.t('done')+': '+str(p)), quiet=automatic, progress=True)
    def verify(self):
        p = QFileDialog.getExistingDirectory(self,self.t('verify'),self.dest.text())
        if p: self.start(lambda report: core.verify(Path(p),report), lambda files: self.status.setText(self.t('valid')+str(len(files))), progress=True)
    def restore(self):
        p = QFileDialog.getExistingDirectory(self,self.t('verify'),self.dest.text())
        if not p: return
        QMessageBox.information(self,self.t('restore'),self.t('restore_hint')); parent = QFileDialog.getExistingDirectory(self,self.t('choose'))
        if parent:
            from datetime import datetime
            dest = Path(parent)/('codex-restored-'+datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
            self.start(lambda: core.restore(Path(p),dest),lambda result: self.status.setText(self.t('done')+': '+str(result)))
    def toggle_schedule(self,checked):
        if checked: QMessageBox.information(self,self.t('backup'),self.t('schedule_hint')); self.update_timer()
        else: self.timer.stop()
    def update_timer(self):
        if self.schedule.isChecked(): self.timer.start(self.minutes.value()*60000)
    def auto_backup(self): self.backup(True)
    def closeEvent(self,event):
        if self.busy: event.ignore(); return
        self.settings.setValue('home',self.home.currentText()); self.settings.setValue('dest',self.dest.text()); self.settings.setValue('language',self.lang); self.timer.stop(); event.accept()

STYLE = '''
QWidget { background: #10151d; color: #e5eaf2; font-size: 13px; }
QLabel#hero { font-size: 27px; font-weight: 700; }
QLabel#muted { color: #99a8bd; }
QLineEdit, QComboBox, QSpinBox, QPlainTextEdit, QTableWidget { background: #18212e; border: 1px solid #354154; border-radius: 6px; padding: 6px; selection-background-color: #284f78; }
QPushButton { background: #202c3c; border: 1px solid #3b4b60; border-radius: 6px; padding: 8px 13px; }
QPushButton:hover { background: #2b3d53; } QPushButton:disabled { color: #6f7a8b; background: #151c26; }
QProgressBar { border: 1px solid #354154; border-radius: 4px; text-align: center; } QProgressBar::chunk { background: #2865a2; }
QPushButton#primary { background: #2865a2; border-color: #4b8ac4; font-weight: bold; }
QPushButton#primary:disabled { background: #263648; color: #8190a3; }
QHeaderView::section { background: #202c3c; color: #c6d3e6; border: 0; padding: 8px; }
QTableWidget { gridline-color: #283648; } QSplitter::handle { background: #354154; width: 5px; }
'''

def main():
    app = QApplication(sys.argv); app.setApplicationName('Codex Recovery Manager'); app.setStyle('Fusion'); app.setStyleSheet(STYLE); window = Window(); window.show(); return app.exec()
