import os, sqlite3
from datetime import datetime, timedelta
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, session, flash, g
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

app = Flask(__name__)
app.secret_key = 'change-this-secret'
DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'kseb.db')
UPLOADS = os.path.join(app.root_path, 'static', 'uploads')
os.makedirs(UPLOADS, exist_ok=True)

FAULTS = ['No power', 'Voltage fluctuation', 'Transformer fault', 'Line breakdown']
STAGES = ['Registered', 'Assigned', 'On the Way', 'Work in Progress', 'Resolved']
NEXT = {'Assigned': ('Accept job', 'On the Way'), 'On the Way': ('Start work', 'Work in Progress'),
        'Work in Progress': ('Mark resolved', 'Resolved')}
ROLES = {'consumer': 'Consumer', 'office': 'Section office', 'technician': 'Technician', 'admin': 'Admin'}

SCHEMA = '''
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, username TEXT UNIQUE, name TEXT, phone TEXT,
  password_hash TEXT, role TEXT);
CREATE TABLE IF NOT EXISTS complaints(id INTEGER PRIMARY KEY, code TEXT, consumer_id INTEGER, fault_type TEXT,
  description TEXT, photo TEXT, lat REAL, lng REAL, area TEXT, status TEXT DEFAULT 'Registered',
  technician_id INTEGER, eta TEXT, created_at TEXT, resolved_at TEXT);
CREATE TABLE IF NOT EXISTS history(id INTEGER PRIMARY KEY, complaint_id INTEGER, status TEXT, remark TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS notifications(id INTEGER PRIMARY KEY, user_id INTEGER, message TEXT, at TEXT);
'''

def now(): return datetime.now().strftime('%Y-%m-%d %H:%M')

def db():
    if 'db' not in g:
        g.db = sqlite3.connect(DB); g.db.row_factory = sqlite3.Row
    return g.db

@app.teardown_appcontext
def close_db(_):
    d = g.pop('db', None)
    if d: d.close()

def init_db():
    con = sqlite3.connect(DB); con.executescript(SCHEMA)
    if not con.execute('SELECT 1 FROM users').fetchone():
        staff = [('office', 'Section Office Vadakara', '0496 2500000', 'office123', 'office'),
                 ('admin', 'KSEB Admin', '0471 2514000', 'admin123', 'admin'),
                 ('anil', 'Anil Kumar', '9847011001', 'tech123', 'technician'),
                 ('rajesh', 'Rajesh P', '9847011002', 'tech123', 'technician'),
                 ('biju', 'Biju M', '9847011003', 'tech123', 'technician')]
        for u, n, p, pw, r in staff:
            con.execute('INSERT INTO users(username,name,phone,password_hash,role) VALUES(?,?,?,?,?)',
                        (u, n, p, generate_password_hash(pw), r))
    con.commit(); con.close()

def role_required(role):
    def deco(f):
        @wraps(f)
        def wrapper(*a, **k):
            if session.get('role') != role:
                return redirect(url_for('login', role=role))
            return f(*a, **k)
        return wrapper
    return deco

# Notification module: stored in the database and printed in the terminal.
# Replace with Firebase Cloud Messaging / an SMS gateway for real push/SMS.
def notify(user_id, message):
    db().execute('INSERT INTO notifications(user_id,message,at) VALUES(?,?,?)', (user_id, message, now()))
    print(f'[PUSH/SMS] {message}')

# ---------- Login / logout ----------
@app.route('/')
def home():
    return render_template('home.html', roles=ROLES)

@app.route('/login/<role>', methods=['GET', 'POST'])
def login(role):
    if role not in ROLES: return redirect(url_for('home'))
    if request.method == 'POST':
        u = db().execute('SELECT * FROM users WHERE username=? AND role=?',
                         (request.form['username'].strip().lower(), role)).fetchone()
        if u and check_password_hash(u['password_hash'], request.form['password']):
            session.clear(); session.update(uid=u['id'], role=role, name=u['name'])
            return redirect(url_for(role))
        flash(f'Incorrect username or password for {ROLES[role]} login.')
    return render_template('login.html', role=role, roles=ROLES)

@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        f = request.form
        if not (f['consumer_no'].isdigit() and len(f['consumer_no']) == 10) or len(f['password']) < 6:
            flash('Enter a 10-digit consumer number and a password of 6 or more characters.')
        else:
            try:
                db().execute('INSERT INTO users(username,name,phone,password_hash,role) VALUES(?,?,?,?,"consumer")',
                             (f['consumer_no'], f['name'], f['phone'], generate_password_hash(f['password'])))
                db().commit(); flash('Account created. Please sign in.')
                return redirect(url_for('login', role='consumer'))
            except sqlite3.IntegrityError:
                flash('This consumer number is already registered.')
    return render_template('register.html')

@app.route('/logout')
def logout():
    session.clear(); return redirect(url_for('home'))

# ---------- Consumer ----------
@app.route('/consumer')
@role_required('consumer')
def consumer():
    rows = db().execute('''SELECT c.*, t.name tech_name, t.phone tech_phone FROM complaints c
        LEFT JOIN users t ON t.id=c.technician_id WHERE consumer_id=? ORDER BY c.id DESC''', (session['uid'],)).fetchall()
    notes = db().execute('SELECT * FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 8', (session['uid'],)).fetchall()
    return render_template('consumer.html', rows=rows, notes=notes, faults=FAULTS, stages=STAGES)

@app.route('/consumer/new', methods=['POST'])
@role_required('consumer')
def new_complaint():
    f = request.form; photo = request.files.get('photo'); fn = None
    if photo and photo.filename:
        fn = datetime.now().strftime('%Y%m%d%H%M%S_') + secure_filename(photo.filename)
        photo.save(os.path.join(UPLOADS, fn))
    cur = db().execute('''INSERT INTO complaints(consumer_id,fault_type,description,photo,lat,lng,area,created_at)
        VALUES(?,?,?,?,?,?,?,?)''', (session['uid'], f['fault_type'], f['description'], fn,
                                     f.get('lat') or None, f.get('lng') or None, f['area'], now()))
    code = f'KSEB-{datetime.now().year}-{cur.lastrowid:04d}'
    db().execute('UPDATE complaints SET code=? WHERE id=?', (code, cur.lastrowid))
    db().execute('INSERT INTO history(complaint_id,status,at) VALUES(?,?,?)', (cur.lastrowid, 'Registered', now()))
    notify(session['uid'], f'{code}: complaint registered. A technician will be assigned shortly.')
    db().commit(); flash(f'Complaint registered. Your complaint ID is {code}.')
    return redirect(url_for('consumer'))

# ---------- Section office ----------
@app.route('/office')
@role_required('office')
def office():
    rows = db().execute('''SELECT c.*, u.username consumer_no, t.name tech_name FROM complaints c
        JOIN users u ON u.id=c.consumer_id LEFT JOIN users t ON t.id=c.technician_id ORDER BY c.id DESC''').fetchall()
    techs = db().execute("SELECT id,name FROM users WHERE role='technician'").fetchall()
    return render_template('office.html', rows=rows, techs=techs)

@app.route('/office/assign/<int:cid>', methods=['POST'])
@role_required('office')
def assign(cid):
    c = db().execute('SELECT * FROM complaints WHERE id=?', (cid,)).fetchone()
    tid = request.form.get('technician_id')
    if c and c['status'] == 'Registered' and tid:
        eta = (datetime.now() + timedelta(minutes=90)).strftime('%Y-%m-%d %H:%M')
        db().execute("UPDATE complaints SET technician_id=?, status='Assigned', eta=? WHERE id=?", (tid, eta, cid))
        db().execute('INSERT INTO history(complaint_id,status,at) VALUES(?,?,?)', (cid, 'Assigned', now()))
        notify(c['consumer_id'], f"{c['code']}: technician assigned. Estimated restoration by {eta}.")
        db().commit()
    return redirect(url_for('office'))

# ---------- Technician ----------
@app.route('/technician')
@role_required('technician')
def technician():
    jobs = db().execute("SELECT * FROM complaints WHERE technician_id=? AND status<>'Resolved' ORDER BY id DESC",
                        (session['uid'],)).fetchall()
    return render_template('technician.html', jobs=jobs, nxt=NEXT)

@app.route('/technician/update/<int:cid>', methods=['POST'])
@role_required('technician')
def update(cid):
    c = db().execute('SELECT * FROM complaints WHERE id=? AND technician_id=?', (cid, session['uid'])).fetchone()
    if c and c['status'] in NEXT:
        new = NEXT[c['status']][1]
        db().execute('UPDATE complaints SET status=?, resolved_at=? WHERE id=?',
                     (new, now() if new == 'Resolved' else None, cid))
        db().execute('INSERT INTO history(complaint_id,status,remark,at) VALUES(?,?,?,?)',
                     (cid, new, request.form.get('remark') or None, now()))
        notify(c['consumer_id'], f"{c['code']}: status is now \"{new}\".")
        db().commit()
    return redirect(url_for('technician'))

# ---------- Admin reports ----------
@app.route('/admin')
@role_required('admin')
def admin():
    d = db()
    rows = d.execute('SELECT * FROM complaints').fetchall()
    def mins(r): return (datetime.strptime(r['resolved_at'], '%Y-%m-%d %H:%M') -
                         datetime.strptime(r['created_at'], '%Y-%m-%d %H:%M')).total_seconds() / 60
    done = [r for r in rows if r['resolved_at']]
    avg = round(sum(mins(r) for r in done) / len(done)) if done else None
    areas = d.execute("SELECT COALESCE(NULLIF(area,''),'Unknown') area, COUNT(*) n FROM complaints GROUP BY 1").fetchall()
    techs = []
    for t in d.execute("SELECT id,name FROM users WHERE role='technician'").fetchall():
        mine = [r for r in done if r['technician_id'] == t['id']]
        techs.append((t['name'], len(mine), round(sum(mins(r) for r in mine) / len(mine)) if mine else None))
    return render_template('admin.html', total=len(rows), open_n=len(rows) - len(done), avg=avg, areas=areas, techs=techs)

if __name__ == '__main__':
    init_db()
    app.run(debug=True)
