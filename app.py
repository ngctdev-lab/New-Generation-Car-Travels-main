import csv, io, os
from datetime import datetime, timedelta
from functools import wraps
from bson import ObjectId
from dotenv import load_dotenv
from flask import Flask, Response, flash, redirect, render_template, request, session, url_for
from pymongo import MongoClient
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

load_dotenv()

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_port=1)


def env_bool(name, default=False):
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")

def env_int(name, default=0):
    val = os.getenv(name)
    if val is None:
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


app.secret_key = os.getenv('APP_SECRET_KEY', 'dev-only-change-me')
is_debug = env_bool('FLASK_DEBUG', False)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    SESSION_COOKIE_SECURE=env_bool('SESSION_COOKIE_SECURE', not is_debug),
    PERMANENT_SESSION_LIFETIME=timedelta(hours=env_int('SESSION_HOURS', 12)),
)
MONGO_URI = os.getenv('MONGO_URI', 'mongodb+srv://ngctdev:ngctdev@cluster0.zhj80lq.mongodb.net/?appName=Cluster0')
DB_NAME = os.getenv('MONGO_DB_NAME', 'New_Generation_Car_Travels')
client = MongoClient(MONGO_URI)
db = client[DB_NAME]
customers_col = db['customers']
vehicles_col = db['vehicles']
drivers_col = db['drivers']
bookings_col = db['bookings']
trips_col = db['trips']
payments_col = db['payments']
requests_col = db['booking_requests']
staff_col = db['staff']

TRIP_TYPES = ['ONE WAY','ROUND TRIP','SELF DRIVE','AIRPORT TRANSFER','TOUR PACKAGE','MULTI CITY']
BOOKING_STATES = ['Pending','Confirmed','Driver Assigned','Trip Started','Trip Completed','Cancelled']
VEHICLE_STATUS = ['Available','Booked','Maintenance','Inactive']
DRIVER_STATUS = ['Available','On Trip','Off Duty','Inactive']
TRIP_STATUS = ['Planned','Trip Started','Trip Completed','Cancelled']
PAYMENT_METHODS = ['Cash','UPI','Card','Bank Transfer']
STAFF_PERMISSIONS = [
    'view_dashboard',
    'view_bookings',
    'manage_bookings',
    'view_vehicles',
    'manage_vehicles',
    'view_drivers',
    'manage_drivers',
    'view_trips',
    'manage_trips',
    'view_payments',
    'manage_payments',
    'view_customers',
    'view_requests',
]

def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get('admin'):
            return redirect(url_for('admin_login'))
        return fn(*args, **kwargs)
    return wrapper


def clear_user_sessions():
    session.pop('admin', None)
    session.pop('staff_id', None)
    session.pop('staff_permissions', None)
    session.pop('driver_id', None)


def get_staff_permissions():
    return set(session.get('staff_permissions', []))


def can_access(permission):
    if session.get('admin'):
        return True
    if not session.get('staff_id'):
        return False
    return permission in get_staff_permissions()


def permission_required(permission):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if can_access(permission):
                return fn(*args, **kwargs)
            flash('Access denied.', 'danger')
            if session.get('staff_id'):
                return redirect(url_for('staff_dashboard'))
            return redirect(url_for('admin_login'))
        return wrapper
    return decorator


def verify_secret(stored_value, provided_value):
    if not stored_value:
        return False
    # Backward compatibility for old plain-text values.
    if stored_value.startswith("scrypt:") or stored_value.startswith("pbkdf2:"):
        return check_password_hash(stored_value, provided_value)
    return stored_value == provided_value

def driver_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get('driver_id'):
            return redirect(url_for('driver_login'))
        return fn(*args, **kwargs)
    return wrapper

def to_obj_id(value):
    try: return ObjectId(value)
    except Exception: return None

def parse_float(v, d=0.0):
    try: return float(v)
    except Exception: return d

def parse_int(v, d=0):
    try: return int(v)
    except Exception: return d

def parse_datetime(v):
    if not v: return None
    for fmt in ('%Y-%m-%d', '%Y-%m-%dT%H:%M'):
        try: return datetime.strptime(v, fmt)
        except ValueError: pass
    return None


def sync_booking_assignment(vehicle_id, driver_id, status):
    vehicle_status = 'Booked' if status in ['Confirmed', 'Driver Assigned', 'Trip Started'] else 'Available'
    driver_status = 'On Trip' if status in ['Driver Assigned', 'Trip Started'] else 'Available'
    if vehicle_id:
        vehicles_col.update_one({'_id': vehicle_id}, {'$set': {'status': vehicle_status, 'updated_at': datetime.utcnow()}})
    if driver_id:
        drivers_col.update_one({'_id': driver_id}, {'$set': {'status': driver_status, 'updated_at': datetime.utcnow()}})


def refresh_vehicle_status(vehicle_id):
    if not vehicle_id:
        return
    has_active_or_planned = trips_col.count_documents({'vehicle_id': vehicle_id, 'status': {'$in': ['Planned', 'Trip Started']}}) > 0
    vehicles_col.update_one(
        {'_id': vehicle_id},
        {'$set': {'status': 'Booked' if has_active_or_planned else 'Available', 'updated_at': datetime.utcnow()}}
    )


def refresh_driver_status(driver_id):
    if not driver_id:
        return
    is_on_trip = trips_col.count_documents({'driver_id': driver_id, 'status': 'Trip Started'}) > 0
    drivers_col.update_one(
        {'_id': driver_id},
        {'$set': {'status': 'On Trip' if is_on_trip else 'Available', 'updated_at': datetime.utcnow()}}
    )


def derive_booking_status_from_trips(booking_id):
    if not booking_id:
        return None
    statuses = [x.get('status') for x in trips_col.find({'booking_id': booking_id}, {'status': 1})]
    if not statuses:
        return 'Confirmed'
    if 'Trip Started' in statuses:
        return 'Trip Started'
    if 'Planned' in statuses:
        return 'Driver Assigned'
    if 'Trip Completed' in statuses:
        return 'Trip Completed'
    if all(x == 'Cancelled' for x in statuses):
        return 'Cancelled'
    return 'Confirmed'


def refresh_booking_status_from_trips(booking_id):
    if not booking_id:
        return
    booking = bookings_col.find_one({'_id': booking_id}, {'customer_id': 1, 'status': 1})
    if not booking:
        return
    new_status = derive_booking_status_from_trips(booking_id)
    old_status = booking.get('status')
    bookings_col.update_one({'_id': booking_id}, {'$set': {'status': new_status, 'updated_at': datetime.utcnow()}})
    if old_status == 'Trip Completed' or new_status == 'Trip Completed':
        recompute_customer_stats(booking.get('customer_id'))

def upsert_customer(name, phone, email='', notes=''):
    phone = (phone or '').strip()
    if not phone: return None
    existing = customers_col.find_one({'phone': phone})
    if existing:
        customers_col.update_one({'_id': existing['_id']}, {'$set': {
            'name': name or existing.get('name',''),
            'email': email or existing.get('email',''),
            'notes': notes or existing.get('notes',''),
            'updated_at': datetime.utcnow()
        }})
        return existing['_id']
    return customers_col.insert_one({
        'name': name or '', 'phone': phone, 'email': email or '', 'notes': notes or '',
        'trips_completed': 0, 'total_spent': 0.0, 'preferred_vehicle': '',
        'created_at': datetime.utcnow(), 'updated_at': datetime.utcnow()
    }).inserted_id

def recompute_customer_stats(customer_id):
    if not customer_id: return
    rows = list(bookings_col.find({'customer_id': customer_id, 'status': 'Trip Completed'}))
    trips_completed = len(rows)
    total_spent = sum(parse_float(x.get('negotiated_price', 0)) for x in rows)
    counts = {}
    for r in rows:
        vt = (r.get('vehicle_type') or '').strip()
        if vt: counts[vt] = counts.get(vt, 0) + 1
    pref = max(counts, key=counts.get) if counts else ''
    is_vip = trips_completed >= 5 or total_spent >= 100000
    customers_col.update_one({'_id': customer_id}, {'$set': {
        'trips_completed': trips_completed, 'total_spent': total_spent,
        'preferred_vehicle': pref, 'vip_customer': is_vip, 'updated_at': datetime.utcnow()
    }})

def booking_code():
    return f"BK{datetime.utcnow().strftime('%Y%m')}-{bookings_col.count_documents({})+1:04d}"


def date_input_value(dt):
    if not dt:
        return ""
    if isinstance(dt, str):
        return dt
    return dt.strftime("%Y-%m-%d")


def datetime_input_value(dt):
    if not dt:
        return ""
    if isinstance(dt, str):
        return dt
    return dt.strftime("%Y-%m-%dT%H:%M")


def get_pagination_args(default_size=10, max_size=100):
    page = parse_int(request.args.get('page', 1), 1)
    page_size = parse_int(request.args.get('page_size', default_size), default_size)
    page = 1 if page < 1 else page
    if page_size < 1:
        page_size = default_size
    if page_size > max_size:
        page_size = max_size
    return page, page_size


def pagination_meta(total, page, page_size):
    pages = (total + page_size - 1) // page_size if total else 1
    if page > pages:
        page = pages
    return {
        'total': total,
        'page': page,
        'page_size': page_size,
        'pages': pages,
        'has_prev': page > 1,
        'has_next': page < pages,
        'prev_page': page - 1 if page > 1 else 1,
        'next_page': page + 1 if page < pages else pages,
    }

def add_lookup_data(rows):
    c_map = {str(x['_id']): x for x in customers_col.find({}, {'name':1,'phone':1,'email':1})}
    v_map = {str(x['_id']): x for x in vehicles_col.find({}, {'name':1,'model':1,'registration_number':1})}
    d_map = {str(x['_id']): x for x in drivers_col.find({}, {'name':1,'phone':1})}
    b_map = {str(x['_id']): x for x in bookings_col.find({}, {'booking_code':1,'pickup_location':1,'drop_location':1,'phone_number':1})}
    for row in rows:
        row['customer'] = c_map.get(str(row.get('customer_id','')))
        row['vehicle'] = v_map.get(str(row.get('vehicle_id','')))
        row['driver'] = d_map.get(str(row.get('driver_id','')))
        row['booking'] = b_map.get(str(row.get('booking_id','')))
    return rows

def build_dashboard_metrics():
    now = datetime.utcnow()
    start_today = datetime(now.year, now.month, now.day)
    end_today = start_today + timedelta(days=1)
    start_month = datetime(now.year, now.month, 1)
    rev_today = sum(parse_float(x.get('amount',0)) for x in payments_col.find({'paid_at': {'$gte': start_today, '$lt': end_today}}))
    rev_month = sum(parse_float(x.get('amount',0)) for x in payments_col.find({'paid_at': {'$gte': start_month}}))
    return {
        'today_bookings': bookings_col.count_documents({'created_at': {'$gte': start_today, '$lt': end_today}}),
        'active_trips': trips_col.count_documents({'status': 'Trip Started'}),
        'completed_trips': trips_col.count_documents({'status': 'Trip Completed'}),
        'rev_today': rev_today,
        'rev_month': rev_month,
        'cars_running': vehicles_col.count_documents({'status': 'Booked'}),
        'drivers_on_duty': drivers_col.count_documents({'status': 'On Trip'}),
        'popular_routes': list(bookings_col.aggregate([
            {'$group': {'_id': {'pickup':'$pickup_location','drop':'$drop_location'}, 'count': {'$sum': 1}}},
            {'$sort': {'count': -1}}, {'$limit': 5}
        ])),
        'heatmap': list(bookings_col.aggregate([
            {'$group': {'_id':'$pickup_location', 'count': {'$sum': 1}}},
            {'$sort': {'count': -1}}, {'$limit': 8}
        ])),
        'repeat_customers': list(customers_col.find({'trips_completed': {'$gte': 2}}).sort('trips_completed', -1).limit(5)),
        'vip_customers': list(customers_col.find({'$or': [{'vip_customer': True}, {'trips_completed': {'$gte': 5}}, {'total_spent': {'$gte': 100000}}]}).sort('total_spent', -1).limit(5))
    }


def export_dataset(kind):
    if kind == 'bookings':
        headers = ['Booking Code','Customer','Phone','Pickup','Drop','Trip Type','Price','Advance','Status','Start Date','End Date']
        rows = []
        for row in bookings_col.find().sort('created_at', -1):
            rows.append([
                row.get('booking_code',''),
                row.get('customer_name',''),
                row.get('phone_number',''),
                row.get('pickup_location',''),
                row.get('drop_location',''),
                row.get('trip_type',''),
                row.get('negotiated_price',0),
                row.get('advance_paid',0),
                row.get('status',''),
                row.get('start_date',''),
                row.get('end_date',''),
            ])
        return headers, rows
    if kind == 'payments':
        headers = ['Booking ID','Amount','Type','Method','Transaction','Paid At']
        rows = []
        for row in payments_col.find().sort('paid_at', -1):
            rows.append([
                str(row.get('booking_id','')),
                row.get('amount',0),
                row.get('payment_type',''),
                row.get('payment_method',''),
                row.get('transaction_id',''),
                row.get('paid_at',''),
            ])
        return headers, rows
    if kind == 'customers':
        headers = ['Name','Phone','Email','Trips Completed','Total Spent','Preferred Vehicle','VIP']
        rows = []
        for row in customers_col.find().sort('created_at', -1):
            rows.append([
                row.get('name',''),
                row.get('phone',''),
                row.get('email',''),
                row.get('trips_completed',0),
                row.get('total_spent',0),
                row.get('preferred_vehicle',''),
                'Yes' if row.get('vip_customer') else 'No',
            ])
        return headers, rows
    return None, None


def build_csv_response(kind, headers, rows):
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(headers)
    writer.writerows(rows)
    data = output.getvalue()
    output.close()
    return Response(
        data,
        mimetype='text/csv',
        headers={'Content-Disposition': f'attachment; filename={kind}_export.csv'}
    )


def build_xlsx_response(kind, headers, rows):
    try:
        from openpyxl import Workbook
    except Exception:
        flash('Excel export requires openpyxl. Install dependencies first.', 'danger')
        return redirect(url_for('admin_analytics'))

    wb = Workbook()
    ws = wb.active
    ws.title = kind.title()
    ws.append(headers)
    for row in rows:
        ws.append(row)
    stream = io.BytesIO()
    wb.save(stream)
    stream.seek(0)
    return Response(
        stream.getvalue(),
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        headers={'Content-Disposition': f'attachment; filename={kind}_export.xlsx'}
    )


def build_pdf_table_response(filename, title, headers, rows):
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4, landscape
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
    except Exception:
        flash('PDF export requires reportlab. Install dependencies first.', 'danger')
        return redirect(url_for('admin_analytics'))

    stream = io.BytesIO()
    doc = SimpleDocTemplate(stream, pagesize=landscape(A4))
    styles = getSampleStyleSheet()
    data = [headers] + rows
    table = Table(data, repeatRows=1)
    table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0b3d91')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
        ('FONTSIZE', (0, 0), (-1, -1), 8),
    ]))
    content = [Paragraph(title, styles['Title']), Spacer(1, 8), table]
    doc.build(content)
    stream.seek(0)
    return Response(
        stream.getvalue(),
        mimetype='application/pdf',
        headers={'Content-Disposition': f'attachment; filename={filename}'}
    )

@app.route('/')
def index():
    return render_template('index.html')

@app.route('/about')
def about():
    return render_template('about.html')

@app.route('/contact', methods=['GET', 'POST'])
def contact():
    if request.method == 'POST':
        payload = {
            'name': request.form.get('name', '').strip(),
            'phone': request.form.get('phone', '').strip(),
            'email': request.form.get('email', '').strip(),
            'pickup': request.form.get('pickup', '').strip(),
            'drop': request.form.get('drop', '').strip(),
            'trip_date': request.form.get('trip_date', '').strip(),
            'vehicle_type': request.form.get('vehicle_type', '').strip(),
            'driver_required': request.form.get('driver_required', 'Yes'),
            'notes': request.form.get('notes', '').strip(),
            'status': 'New',
            'created_at': datetime.utcnow(),
        }
        requests_col.insert_one(payload)
        upsert_customer(payload['name'], payload['phone'], payload['email'], payload['notes'])
        flash('Booking request submitted. We will call you shortly.', 'success')
        return redirect(url_for('contact'))
    return render_template('contact.html')

@app.route('/admin/login', methods=['GET', 'POST'])
def admin_login():
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '').strip()
        expected_username = os.getenv('ADMIN_USERNAME', 'admin').strip()
        expected_secret = os.getenv('ADMIN_PASSWORD', '').strip()
        # Prevent the setup placeholder from causing unavoidable login failures.
        if not expected_secret or expected_secret == 'replace-with-strong-password':
            expected_secret = 'admin123'
        if username == expected_username and verify_secret(expected_secret, password):
            clear_user_sessions()
            session['admin'] = True
            return redirect(url_for('admin_dashboard'))
        flash('Invalid admin credentials.', 'danger')
    return render_template('admin_login.html')

@app.route('/admin/logout')
def admin_logout():
    clear_user_sessions()
    return redirect(url_for('index'))

@app.route('/admin')
@admin_required
def admin_root():
    return redirect(url_for('admin_dashboard'))

@app.route('/admin/dashboard')
@admin_required
def admin_dashboard():
    return render_template('admin_dashboard.html', metrics=build_dashboard_metrics())


@app.route('/admin/staff', methods=['GET', 'POST'])
@admin_required
def admin_staff():
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        if staff_col.find_one({'username': username}):
            flash('Staff username already exists.', 'danger')
            return redirect(url_for('admin_staff'))
        selected_permissions = request.form.getlist('permissions')
        raw_password = request.form.get('password', '').strip()
        if not raw_password:
            flash('Password is required.', 'danger')
            return redirect(url_for('admin_staff'))
        staff_col.insert_one({
            'name': request.form.get('name', '').strip(),
            'username': username,
            'password': generate_password_hash(raw_password),
            'permissions': selected_permissions,
            'active': True,
            'created_at': datetime.utcnow(),
            'updated_at': datetime.utcnow(),
        })
        flash('Staff user created.', 'success')
        return redirect(url_for('admin_staff'))
    staff_users = list(staff_col.find().sort('created_at', -1))
    return render_template('admin_staff.html', staff_users=staff_users, all_permissions=STAFF_PERMISSIONS)


@app.route('/admin/staff/<staff_id>/toggle', methods=['POST'])
@admin_required
def admin_toggle_staff(staff_id):
    obj_id = to_obj_id(staff_id)
    staff_user = staff_col.find_one({'_id': obj_id}) if obj_id else None
    if not staff_user:
        flash('Staff user not found.', 'danger')
        return redirect(url_for('admin_staff'))
    staff_col.update_one({'_id': obj_id}, {'$set': {'active': not staff_user.get('active', True), 'updated_at': datetime.utcnow()}})
    flash('Staff status updated.', 'success')
    return redirect(url_for('admin_staff'))


@app.route('/admin/staff/<staff_id>/delete', methods=['POST'])
@admin_required
def admin_delete_staff(staff_id):
    obj_id = to_obj_id(staff_id)
    if obj_id:
        staff_col.delete_one({'_id': obj_id})
        flash('Staff user deleted.', 'warning')
    return redirect(url_for('admin_staff'))


@app.route('/admin/staff/<staff_id>/permissions', methods=['POST'])
@admin_required
def admin_update_staff_permissions(staff_id):
    obj_id = to_obj_id(staff_id)
    if not obj_id:
        return redirect(url_for('admin_staff'))
    selected_permissions = request.form.getlist('permissions')
    staff_col.update_one(
        {'_id': obj_id},
        {'$set': {'permissions': selected_permissions, 'updated_at': datetime.utcnow()}}
    )
    flash('Staff permissions updated.', 'success')
    return redirect(url_for('admin_staff'))


@app.route('/admin/staff/<staff_id>/password', methods=['POST'])
@admin_required
def admin_update_staff_password(staff_id):
    obj_id = to_obj_id(staff_id)
    if not obj_id:
        return redirect(url_for('admin_staff'))
    new_password = request.form.get('new_password', '').strip()
    if not new_password:
        flash('New password cannot be empty.', 'danger')
        return redirect(url_for('admin_staff'))
    staff_col.update_one(
        {'_id': obj_id},
        {'$set': {'password': generate_password_hash(new_password), 'updated_at': datetime.utcnow()}}
    )
    flash('Staff password updated.', 'success')
    return redirect(url_for('admin_staff'))


@app.route('/staff/login', methods=['GET', 'POST'])
def staff_login():
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '').strip()
        staff = staff_col.find_one({'username': username, 'active': True})
        if staff and verify_secret(staff.get('password', ''), password):
            # Upgrade old plain-text password storage to hash on successful login.
            if not (staff.get('password', '').startswith('scrypt:') or staff.get('password', '').startswith('pbkdf2:')):
                staff_col.update_one(
                    {'_id': staff['_id']},
                    {'$set': {'password': generate_password_hash(password), 'updated_at': datetime.utcnow()}}
                )
            clear_user_sessions()
            session['staff_id'] = str(staff['_id'])
            session['staff_permissions'] = staff.get('permissions', [])
            return redirect(url_for('staff_dashboard'))
        flash('Invalid staff credentials.', 'danger')
    return render_template('staff_login.html')


@app.route('/staff/logout')
def staff_logout():
    clear_user_sessions()
    return redirect(url_for('index'))


@app.route('/staff/dashboard')
def staff_dashboard():
    if not session.get('staff_id'):
        return redirect(url_for('staff_login'))
    metrics = build_dashboard_metrics()
    return render_template('staff_dashboard.html', metrics=metrics, permissions=get_staff_permissions())

@app.route('/admin/bookings')
@permission_required('view_bookings')
def admin_bookings():
    q = request.args.get('q', '').strip()
    status_filter = request.args.get('status', 'All').strip()
    page, page_size = get_pagination_args()

    filters = []
    if status_filter and status_filter != 'All':
        filters.append({'status': status_filter})
    if q:
        filters.append({'$or': [
            {'booking_code': {'$regex': q, '$options': 'i'}},
            {'customer_name': {'$regex': q, '$options': 'i'}},
            {'phone_number': {'$regex': q, '$options': 'i'}},
            {'pickup_location': {'$regex': q, '$options': 'i'}},
            {'drop_location': {'$regex': q, '$options': 'i'}},
            {'trip_type': {'$regex': q, '$options': 'i'}},
        ]})
    query = {} if not filters else (filters[0] if len(filters) == 1 else {'$and': filters})
    total = bookings_col.count_documents(query)
    skip = (page - 1) * page_size
    rows = list(bookings_col.find(query).sort('created_at', -1).skip(skip).limit(page_size))
    add_lookup_data(rows)
    return render_template(
        'admin_bookings.html',
        bookings=rows,
        states=BOOKING_STATES,
        q=q,
        status_filter=status_filter,
        can_manage=can_access('manage_bookings'),
        pagination=pagination_meta(total, page, page_size),
    )

@app.route('/admin/bookings/new', methods=['GET','POST'])
@permission_required('manage_bookings')
def admin_new_booking():
    if request.method == 'POST':
        customer_name = request.form.get('customer_name','').strip()
        phone = request.form.get('phone_number','').strip()
        email = request.form.get('email','').strip()
        customer_id = upsert_customer(customer_name, phone, email, request.form.get('notes',''))
        vehicle_id = to_obj_id(request.form.get('vehicle_id',''))
        driver_id = to_obj_id(request.form.get('driver_id',''))
        payload = {
            'booking_code': booking_code(),
            'customer_id': customer_id,
            'customer_name': customer_name,
            'phone_number': phone,
            'pickup_location': request.form.get('pickup_location','').strip(),
            'drop_location': request.form.get('drop_location','').strip(),
            'trip_type': request.form.get('trip_type','ONE WAY'),
            'trip_distance': parse_float(request.form.get('trip_distance',0)),
            'vehicle_type': request.form.get('vehicle_type','').strip(),
            'vehicle_id': vehicle_id,
            'driver_required': request.form.get('driver_required','Yes'),
            'driver_id': driver_id,
            'negotiated_price': parse_float(request.form.get('negotiated_price',0)),
            'advance_paid': parse_float(request.form.get('advance_paid',0)),
            'payment_method': request.form.get('payment_method','Cash'),
            'start_date': parse_datetime(request.form.get('start_date','')),
            'end_date': parse_datetime(request.form.get('end_date','')),
            'status': request.form.get('status','Pending'),
            'notes': request.form.get('notes','').strip(),
            'created_at': datetime.utcnow(),
            'updated_at': datetime.utcnow(),
        }
        result = bookings_col.insert_one(payload)
        if payload['advance_paid'] > 0:
            payments_col.insert_one({
                'booking_id': result.inserted_id,
                'amount': payload['advance_paid'],
                'payment_type': 'Advance',
                'payment_method': payload['payment_method'],
                'upi_id': request.form.get('upi_id','').strip(),
                'transaction_id': request.form.get('transaction_id','').strip(),
                'invoice_generated': False,
                'paid_at': datetime.utcnow(),
            })
        sync_booking_assignment(vehicle_id, driver_id, payload['status'])
        if payload['status'] == 'Trip Completed':
            recompute_customer_stats(customer_id)
        flash('Booking created.', 'success')
        return redirect(url_for('admin_bookings'))
    return render_template('admin_booking_form.html', trip_types=TRIP_TYPES, states=BOOKING_STATES, payment_methods=PAYMENT_METHODS, vehicles=list(vehicles_col.find().sort('name',1)), drivers=list(drivers_col.find().sort('name',1)))

@app.route('/admin/bookings/<booking_id>/status', methods=['POST'])
@permission_required('manage_bookings')
def admin_booking_status(booking_id):
    obj_id = to_obj_id(booking_id)
    booking = bookings_col.find_one({'_id': obj_id}) if obj_id else None
    if not booking:
        flash('Booking not found.', 'danger')
        return redirect(url_for('admin_bookings'))
    old_status = booking.get('status', 'Pending')
    status = request.form.get('status','Pending')
    bookings_col.update_one({'_id': obj_id}, {'$set': {'status': status, 'updated_at': datetime.utcnow()}})
    sync_booking_assignment(booking.get('vehicle_id'), booking.get('driver_id'), status)
    if old_status == 'Trip Completed' or status == 'Trip Completed':
        recompute_customer_stats(booking.get('customer_id'))
    flash('Booking status updated.', 'success')
    return redirect(url_for('admin_bookings'))


@app.route('/admin/bookings/<booking_id>/edit', methods=['GET', 'POST'])
@permission_required('manage_bookings')
def admin_edit_booking(booking_id):
    obj_id = to_obj_id(booking_id)
    booking = bookings_col.find_one({'_id': obj_id}) if obj_id else None
    if not booking:
        flash('Booking not found.', 'danger')
        return redirect(url_for('admin_bookings'))

    if request.method == 'POST':
        old_vehicle_id = booking.get('vehicle_id')
        old_driver_id = booking.get('driver_id')
        old_customer_id = booking.get('customer_id')
        old_status = booking.get('status', 'Pending')
        customer_name = request.form.get('customer_name', '').strip()
        phone = request.form.get('phone_number', '').strip()
        email = request.form.get('email', '').strip()
        customer_id = upsert_customer(customer_name, phone, email, request.form.get('notes', ''))
        vehicle_id = to_obj_id(request.form.get('vehicle_id', ''))
        driver_id = to_obj_id(request.form.get('driver_id', ''))

        payload = {
            'customer_id': customer_id,
            'customer_name': customer_name,
            'phone_number': phone,
            'pickup_location': request.form.get('pickup_location', '').strip(),
            'drop_location': request.form.get('drop_location', '').strip(),
            'trip_type': request.form.get('trip_type', 'ONE WAY'),
            'trip_distance': parse_float(request.form.get('trip_distance', 0)),
            'vehicle_type': request.form.get('vehicle_type', '').strip(),
            'vehicle_id': vehicle_id,
            'driver_required': request.form.get('driver_required', 'Yes'),
            'driver_id': driver_id,
            'negotiated_price': parse_float(request.form.get('negotiated_price', 0)),
            'advance_paid': parse_float(request.form.get('advance_paid', 0)),
            'payment_method': request.form.get('payment_method', 'Cash'),
            'start_date': parse_datetime(request.form.get('start_date', '')),
            'end_date': parse_datetime(request.form.get('end_date', '')),
            'status': request.form.get('status', 'Pending'),
            'notes': request.form.get('notes', '').strip(),
            'updated_at': datetime.utcnow(),
        }
        bookings_col.update_one({'_id': obj_id}, {'$set': payload})
        if old_vehicle_id and old_vehicle_id != vehicle_id:
            vehicles_col.update_one({'_id': old_vehicle_id}, {'$set': {'status': 'Available', 'updated_at': datetime.utcnow()}})
        if old_driver_id and old_driver_id != driver_id:
            drivers_col.update_one({'_id': old_driver_id}, {'$set': {'status': 'Available', 'updated_at': datetime.utcnow()}})
        sync_booking_assignment(vehicle_id, driver_id, payload['status'])
        if old_customer_id and old_customer_id != customer_id:
            recompute_customer_stats(old_customer_id)
        if old_status == 'Trip Completed' or payload['status'] == 'Trip Completed':
            recompute_customer_stats(customer_id or old_customer_id)
        flash('Booking updated.', 'success')
        return redirect(url_for('admin_bookings'))

    customer = customers_col.find_one({'_id': booking.get('customer_id')}) if booking.get('customer_id') else None
    booking['email'] = (customer or {}).get('email', '')
    booking['start_date_value'] = date_input_value(booking.get('start_date'))
    booking['end_date_value'] = date_input_value(booking.get('end_date'))
    return render_template(
        'admin_booking_form.html',
        trip_types=TRIP_TYPES,
        states=BOOKING_STATES,
        payment_methods=PAYMENT_METHODS,
        vehicles=list(vehicles_col.find().sort('name', 1)),
        drivers=list(drivers_col.find().sort('name', 1)),
        booking=booking,
        is_edit=True,
    )


@app.route('/admin/bookings/<booking_id>/delete', methods=['POST'])
@permission_required('manage_bookings')
def admin_delete_booking(booking_id):
    obj_id = to_obj_id(booking_id)
    booking = bookings_col.find_one({'_id': obj_id}) if obj_id else None
    if not booking:
        flash('Booking not found.', 'danger')
        return redirect(url_for('admin_bookings'))

    sync_booking_assignment(booking.get('vehicle_id'), booking.get('driver_id'), 'Cancelled')

    customer_id = booking.get('customer_id')
    trips_col.delete_many({'booking_id': obj_id})
    payments_col.delete_many({'booking_id': obj_id})
    bookings_col.delete_one({'_id': obj_id})
    if customer_id:
        recompute_customer_stats(customer_id)
    flash('Booking and linked records deleted.', 'warning')
    return redirect(url_for('admin_bookings'))

@app.route('/admin/vehicles', methods=['GET','POST'])
@permission_required('view_vehicles')
def admin_vehicles():
    if request.method == 'POST':
        if not can_access('manage_vehicles'):
            flash('Access denied.', 'danger')
            return redirect(url_for('admin_vehicles'))
        vehicles_col.insert_one({
            'name': request.form.get('name','').strip(), 'brand': request.form.get('brand','').strip(),
            'model': request.form.get('model','').strip(), 'vehicle_type': request.form.get('vehicle_type','').strip(),
            'fuel_type': request.form.get('fuel_type','').strip(), 'registration_number': request.form.get('registration_number','').strip(),
            'seats': parse_int(request.form.get('seats',0)), 'mileage': parse_float(request.form.get('mileage',0)),
            'transmission': request.form.get('transmission','').strip(), 'self_drive_allowed': request.form.get('self_drive_allowed','No'),
            'driver_required': request.form.get('driver_required','Yes'), 'status': request.form.get('status','Available'),
            'created_at': datetime.utcnow(), 'updated_at': datetime.utcnow(),
        })
        flash('Vehicle added.', 'success')
        return redirect(url_for('admin_vehicles'))
    q = request.args.get('q', '').strip()
    status_filter = request.args.get('status', 'All').strip()
    page, page_size = get_pagination_args()
    filters = []
    if status_filter and status_filter != 'All':
        filters.append({'status': status_filter})
    if q:
        filters.append({'$or': [
            {'name': {'$regex': q, '$options': 'i'}},
            {'brand': {'$regex': q, '$options': 'i'}},
            {'model': {'$regex': q, '$options': 'i'}},
            {'registration_number': {'$regex': q, '$options': 'i'}},
            {'vehicle_type': {'$regex': q, '$options': 'i'}},
        ]})
    query = {} if not filters else (filters[0] if len(filters) == 1 else {'$and': filters})
    total = vehicles_col.count_documents(query)
    skip = (page - 1) * page_size
    vehicles = list(vehicles_col.find(query).sort('created_at', -1).skip(skip).limit(page_size))
    return render_template(
        'admin_vehicles.html',
        vehicles=vehicles,
        statuses=VEHICLE_STATUS,
        q=q,
        status_filter=status_filter,
        can_manage=can_access('manage_vehicles'),
        pagination=pagination_meta(total, page, page_size),
    )

@app.route('/admin/vehicles/<vehicle_id>/status', methods=['POST'])
@permission_required('manage_vehicles')
def admin_vehicle_status(vehicle_id):
    obj_id = to_obj_id(vehicle_id)
    if obj_id:
        vehicles_col.update_one({'_id': obj_id}, {'$set': {'status': request.form.get('status','Available'), 'updated_at': datetime.utcnow()}})
        flash('Vehicle status updated.', 'success')
    return redirect(url_for('admin_vehicles'))


@app.route('/admin/vehicles/<vehicle_id>/edit', methods=['GET', 'POST'])
@permission_required('manage_vehicles')
def admin_edit_vehicle(vehicle_id):
    obj_id = to_obj_id(vehicle_id)
    vehicle = vehicles_col.find_one({'_id': obj_id}) if obj_id else None
    if not vehicle:
        flash('Vehicle not found.', 'danger')
        return redirect(url_for('admin_vehicles'))

    if request.method == 'POST':
        payload = {
            'name': request.form.get('name', '').strip(),
            'brand': request.form.get('brand', '').strip(),
            'model': request.form.get('model', '').strip(),
            'vehicle_type': request.form.get('vehicle_type', '').strip(),
            'fuel_type': request.form.get('fuel_type', '').strip(),
            'registration_number': request.form.get('registration_number', '').strip(),
            'seats': parse_int(request.form.get('seats', 0)),
            'mileage': parse_float(request.form.get('mileage', 0)),
            'transmission': request.form.get('transmission', '').strip(),
            'self_drive_allowed': request.form.get('self_drive_allowed', 'No'),
            'driver_required': request.form.get('driver_required', 'Yes'),
            'status': request.form.get('status', 'Available'),
            'updated_at': datetime.utcnow(),
        }
        vehicles_col.update_one({'_id': obj_id}, {'$set': payload})
        flash('Vehicle updated.', 'success')
        return redirect(url_for('admin_vehicles'))

    return render_template('admin_vehicle_edit.html', vehicle=vehicle, statuses=VEHICLE_STATUS)


@app.route('/admin/vehicles/<vehicle_id>/delete', methods=['POST'])
@permission_required('manage_vehicles')
def admin_delete_vehicle(vehicle_id):
    obj_id = to_obj_id(vehicle_id)
    if not obj_id:
        return redirect(url_for('admin_vehicles'))
    vehicles_col.delete_one({'_id': obj_id})
    flash('Vehicle deleted.', 'warning')
    return redirect(url_for('admin_vehicles'))

@app.route('/admin/drivers', methods=['GET','POST'])
@permission_required('view_drivers')
def admin_drivers():
    if request.method == 'POST':
        if not can_access('manage_drivers'):
            flash('Access denied.', 'danger')
            return redirect(url_for('admin_drivers'))
        drivers_col.insert_one({
            'name': request.form.get('name','').strip(), 'phone': request.form.get('phone','').strip(),
            'license_number': request.form.get('license_number','').strip(), 'license_expiry': parse_datetime(request.form.get('license_expiry','')),
            'experience': parse_int(request.form.get('experience',0)), 'languages': request.form.get('languages','').strip(),
            'rating': parse_float(request.form.get('rating',0)), 'assigned_vehicle': request.form.get('assigned_vehicle','').strip(),
            'status': request.form.get('status','Available'), 'created_at': datetime.utcnow(), 'updated_at': datetime.utcnow(),
        })
        flash('Driver added.', 'success')
        return redirect(url_for('admin_drivers'))
    q = request.args.get('q', '').strip()
    status_filter = request.args.get('status', 'All').strip()
    page, page_size = get_pagination_args()
    filters = []
    if status_filter and status_filter != 'All':
        filters.append({'status': status_filter})
    if q:
        filters.append({'$or': [
            {'name': {'$regex': q, '$options': 'i'}},
            {'phone': {'$regex': q, '$options': 'i'}},
            {'license_number': {'$regex': q, '$options': 'i'}},
            {'languages': {'$regex': q, '$options': 'i'}},
            {'assigned_vehicle': {'$regex': q, '$options': 'i'}},
        ]})
    query = {} if not filters else (filters[0] if len(filters) == 1 else {'$and': filters})
    total = drivers_col.count_documents(query)
    skip = (page - 1) * page_size
    drivers = list(drivers_col.find(query).sort('created_at', -1).skip(skip).limit(page_size))
    return render_template(
        'admin_drivers.html',
        drivers=drivers,
        statuses=DRIVER_STATUS,
        q=q,
        status_filter=status_filter,
        can_manage=can_access('manage_drivers'),
        pagination=pagination_meta(total, page, page_size),
    )

@app.route('/admin/drivers/<driver_id>/status', methods=['POST'])
@permission_required('manage_drivers')
def admin_driver_status(driver_id):
    obj_id = to_obj_id(driver_id)
    if obj_id:
        drivers_col.update_one({'_id': obj_id}, {'$set': {'status': request.form.get('status','Available'), 'updated_at': datetime.utcnow()}})
        flash('Driver status updated.', 'success')
    return redirect(url_for('admin_drivers'))


@app.route('/admin/drivers/<driver_id>/edit', methods=['GET', 'POST'])
@permission_required('manage_drivers')
def admin_edit_driver(driver_id):
    obj_id = to_obj_id(driver_id)
    driver = drivers_col.find_one({'_id': obj_id}) if obj_id else None
    if not driver:
        flash('Driver not found.', 'danger')
        return redirect(url_for('admin_drivers'))

    if request.method == 'POST':
        payload = {
            'name': request.form.get('name', '').strip(),
            'phone': request.form.get('phone', '').strip(),
            'license_number': request.form.get('license_number', '').strip(),
            'license_expiry': parse_datetime(request.form.get('license_expiry', '')),
            'experience': parse_int(request.form.get('experience', 0)),
            'languages': request.form.get('languages', '').strip(),
            'rating': parse_float(request.form.get('rating', 0)),
            'assigned_vehicle': request.form.get('assigned_vehicle', '').strip(),
            'status': request.form.get('status', 'Available'),
            'updated_at': datetime.utcnow(),
        }
        drivers_col.update_one({'_id': obj_id}, {'$set': payload})
        flash('Driver updated.', 'success')
        return redirect(url_for('admin_drivers'))

    driver['license_expiry_value'] = date_input_value(driver.get('license_expiry'))
    return render_template('admin_driver_edit.html', driver=driver, statuses=DRIVER_STATUS)


@app.route('/admin/drivers/<driver_id>/delete', methods=['POST'])
@permission_required('manage_drivers')
def admin_delete_driver(driver_id):
    obj_id = to_obj_id(driver_id)
    if not obj_id:
        return redirect(url_for('admin_drivers'))
    drivers_col.delete_one({'_id': obj_id})
    flash('Driver deleted.', 'warning')
    return redirect(url_for('admin_drivers'))

@app.route('/admin/trips', methods=['GET','POST'])
@permission_required('view_trips')
def admin_trips():
    if request.method == 'POST':
        if not can_access('manage_trips'):
            flash('Access denied.', 'danger')
            return redirect(url_for('admin_trips'))
        booking_id = to_obj_id(request.form.get('booking_id',''))
        driver_id = to_obj_id(request.form.get('driver_id',''))
        vehicle_id = to_obj_id(request.form.get('vehicle_id',''))
        payload = {
            'booking_id': booking_id, 'driver_id': driver_id, 'vehicle_id': vehicle_id,
            'start_time': parse_datetime(request.form.get('start_time','')), 'end_time': parse_datetime(request.form.get('end_time','')),
            'start_odometer': parse_float(request.form.get('start_odometer',0)), 'end_odometer': parse_float(request.form.get('end_odometer',0)),
            'distance': parse_float(request.form.get('distance',0)), 'extra_charges': parse_float(request.form.get('extra_charges',0)),
            'fuel_charges': parse_float(request.form.get('fuel_charges',0)), 'toll_charges': parse_float(request.form.get('toll_charges',0)),
            'final_payment': parse_float(request.form.get('final_payment',0)), 'status': request.form.get('status','Planned'),
            'created_at': datetime.utcnow(), 'updated_at': datetime.utcnow(),
        }
        trips_col.insert_one(payload)
        refresh_booking_status_from_trips(booking_id)
        refresh_driver_status(driver_id)
        refresh_vehicle_status(vehicle_id)
        flash('Trip record saved.', 'success')
        return redirect(url_for('admin_trips'))
    q = request.args.get('q', '').strip()
    status_filter = request.args.get('status', 'All').strip()
    page, page_size = get_pagination_args()
    filters = []
    if status_filter and status_filter != 'All':
        filters.append({'status': status_filter})
    if q:
        booking_ids = [x['_id'] for x in bookings_col.find({'booking_code': {'$regex': q, '$options': 'i'}}, {'_id': 1})]
        driver_ids = [x['_id'] for x in drivers_col.find({'$or': [{'name': {'$regex': q, '$options': 'i'}}, {'phone': {'$regex': q, '$options': 'i'}}]}, {'_id': 1})]
        vehicle_ids = [x['_id'] for x in vehicles_col.find({'$or': [{'name': {'$regex': q, '$options': 'i'}}, {'registration_number': {'$regex': q, '$options': 'i'}}]}, {'_id': 1})]
        or_filters = [{'status': {'$regex': q, '$options': 'i'}}]
        if booking_ids:
            or_filters.append({'booking_id': {'$in': booking_ids}})
        if driver_ids:
            or_filters.append({'driver_id': {'$in': driver_ids}})
        if vehicle_ids:
            or_filters.append({'vehicle_id': {'$in': vehicle_ids}})
        filters.append({'$or': or_filters})
    query = {} if not filters else (filters[0] if len(filters) == 1 else {'$and': filters})
    total = trips_col.count_documents(query)
    skip = (page - 1) * page_size
    trips = list(trips_col.find(query).sort('created_at', -1).skip(skip).limit(page_size))
    add_lookup_data(trips)
    return render_template(
        'admin_trips.html',
        trips=trips,
        statuses=TRIP_STATUS,
        bookings=list(bookings_col.find().sort('created_at', -1).limit(200)),
        drivers=list(drivers_col.find().sort('name', 1)),
        vehicles=list(vehicles_col.find().sort('name', 1)),
        q=q,
        status_filter=status_filter,
        can_manage=can_access('manage_trips'),
        pagination=pagination_meta(total, page, page_size),
    )


@app.route('/admin/trips/<trip_id>/edit', methods=['GET', 'POST'])
@permission_required('manage_trips')
def admin_edit_trip(trip_id):
    obj_id = to_obj_id(trip_id)
    trip = trips_col.find_one({'_id': obj_id}) if obj_id else None
    if not trip:
        flash('Trip not found.', 'danger')
        return redirect(url_for('admin_trips'))

    if request.method == 'POST':
        old_booking_id = trip.get('booking_id')
        old_driver_id = trip.get('driver_id')
        old_vehicle_id = trip.get('vehicle_id')
        payload = {
            'booking_id': to_obj_id(request.form.get('booking_id', '')),
            'driver_id': to_obj_id(request.form.get('driver_id', '')),
            'vehicle_id': to_obj_id(request.form.get('vehicle_id', '')),
            'start_time': parse_datetime(request.form.get('start_time', '')),
            'end_time': parse_datetime(request.form.get('end_time', '')),
            'start_odometer': parse_float(request.form.get('start_odometer', 0)),
            'end_odometer': parse_float(request.form.get('end_odometer', 0)),
            'distance': parse_float(request.form.get('distance', 0)),
            'extra_charges': parse_float(request.form.get('extra_charges', 0)),
            'fuel_charges': parse_float(request.form.get('fuel_charges', 0)),
            'toll_charges': parse_float(request.form.get('toll_charges', 0)),
            'final_payment': parse_float(request.form.get('final_payment', 0)),
            'status': request.form.get('status', 'Planned'),
            'updated_at': datetime.utcnow(),
        }
        trips_col.update_one({'_id': obj_id}, {'$set': payload})
        new_booking_id = payload.get('booking_id')
        if old_booking_id and old_booking_id != new_booking_id:
            refresh_booking_status_from_trips(old_booking_id)
        refresh_booking_status_from_trips(new_booking_id)

        new_driver_id = payload.get('driver_id')
        new_vehicle_id = payload.get('vehicle_id')
        refresh_driver_status(old_driver_id)
        if new_driver_id and new_driver_id != old_driver_id:
            refresh_driver_status(new_driver_id)
        refresh_vehicle_status(old_vehicle_id)
        if new_vehicle_id and new_vehicle_id != old_vehicle_id:
            refresh_vehicle_status(new_vehicle_id)
        flash('Trip updated.', 'success')
        return redirect(url_for('admin_trips'))

    trip['start_time_value'] = datetime_input_value(trip.get('start_time'))
    trip['end_time_value'] = datetime_input_value(trip.get('end_time'))
    return render_template(
        'admin_trip_edit.html',
        trip=trip,
        statuses=TRIP_STATUS,
        bookings=list(bookings_col.find().sort('created_at', -1).limit(200)),
        drivers=list(drivers_col.find().sort('name', 1)),
        vehicles=list(vehicles_col.find().sort('name', 1)),
    )


@app.route('/admin/trips/<trip_id>/delete', methods=['POST'])
@permission_required('manage_trips')
def admin_delete_trip(trip_id):
    obj_id = to_obj_id(trip_id)
    if not obj_id:
        return redirect(url_for('admin_trips'))
    trip = trips_col.find_one({'_id': obj_id}, {'booking_id': 1, 'driver_id': 1, 'vehicle_id': 1})
    trips_col.delete_one({'_id': obj_id})
    if trip:
        refresh_booking_status_from_trips(trip.get('booking_id'))
        refresh_driver_status(trip.get('driver_id'))
        refresh_vehicle_status(trip.get('vehicle_id'))
    flash('Trip deleted.', 'warning')
    return redirect(url_for('admin_trips'))

@app.route('/admin/payments', methods=['GET','POST'])
@permission_required('view_payments')
def admin_payments():
    if request.method == 'POST':
        if not can_access('manage_payments'):
            flash('Access denied.', 'danger')
            return redirect(url_for('admin_payments'))
        payments_col.insert_one({
            'booking_id': to_obj_id(request.form.get('booking_id','')),
            'amount': parse_float(request.form.get('amount',0)), 'payment_type': request.form.get('payment_type','Remaining'),
            'payment_method': request.form.get('payment_method','Cash'), 'upi_id': request.form.get('upi_id','').strip(),
            'transaction_id': request.form.get('transaction_id','').strip(), 'invoice_generated': request.form.get('invoice_generated','No'),
            'paid_at': parse_datetime(request.form.get('paid_at','')) or datetime.utcnow(),
        })
        flash('Payment saved.', 'success')
        return redirect(url_for('admin_payments'))
    q = request.args.get('q', '').strip()
    method_filter = request.args.get('method', 'All').strip()
    page, page_size = get_pagination_args()
    filters = []
    if method_filter and method_filter != 'All':
        filters.append({'payment_method': method_filter})
    if q:
        booking_ids = [x['_id'] for x in bookings_col.find({'booking_code': {'$regex': q, '$options': 'i'}}, {'_id': 1})]
        or_filters = [
            {'transaction_id': {'$regex': q, '$options': 'i'}},
            {'upi_id': {'$regex': q, '$options': 'i'}},
            {'payment_type': {'$regex': q, '$options': 'i'}},
        ]
        if booking_ids:
            or_filters.append({'booking_id': {'$in': booking_ids}})
        filters.append({'$or': or_filters})
    query = {} if not filters else (filters[0] if len(filters) == 1 else {'$and': filters})
    total = payments_col.count_documents(query)
    skip = (page - 1) * page_size
    rows = list(payments_col.find(query).sort('paid_at', -1).skip(skip).limit(page_size))
    add_lookup_data(rows)
    return render_template(
        'admin_payments.html',
        payments=rows,
        payment_methods=PAYMENT_METHODS,
        bookings=list(bookings_col.find().sort('created_at', -1).limit(200)),
        q=q,
        method_filter=method_filter,
        can_manage=can_access('manage_payments'),
        pagination=pagination_meta(total, page, page_size),
    )


@app.route('/admin/payments/<payment_id>/edit', methods=['GET', 'POST'])
@permission_required('manage_payments')
def admin_edit_payment(payment_id):
    obj_id = to_obj_id(payment_id)
    payment = payments_col.find_one({'_id': obj_id}) if obj_id else None
    if not payment:
        flash('Payment not found.', 'danger')
        return redirect(url_for('admin_payments'))

    if request.method == 'POST':
        payload = {
            'booking_id': to_obj_id(request.form.get('booking_id', '')),
            'amount': parse_float(request.form.get('amount', 0)),
            'payment_type': request.form.get('payment_type', 'Remaining'),
            'payment_method': request.form.get('payment_method', 'Cash'),
            'upi_id': request.form.get('upi_id', '').strip(),
            'transaction_id': request.form.get('transaction_id', '').strip(),
            'invoice_generated': request.form.get('invoice_generated', 'No'),
            'paid_at': parse_datetime(request.form.get('paid_at', '')) or datetime.utcnow(),
        }
        payments_col.update_one({'_id': obj_id}, {'$set': payload})
        flash('Payment updated.', 'success')
        return redirect(url_for('admin_payments'))

    payment['paid_at_value'] = datetime_input_value(payment.get('paid_at'))
    return render_template(
        'admin_payment_edit.html',
        payment=payment,
        payment_methods=PAYMENT_METHODS,
        bookings=list(bookings_col.find().sort('created_at', -1).limit(200)),
    )


@app.route('/admin/payments/<payment_id>/delete', methods=['POST'])
@permission_required('manage_payments')
def admin_delete_payment(payment_id):
    obj_id = to_obj_id(payment_id)
    if not obj_id:
        return redirect(url_for('admin_payments'))
    payments_col.delete_one({'_id': obj_id})
    flash('Payment deleted.', 'warning')
    return redirect(url_for('admin_payments'))

@app.route('/admin/invoice/<booking_id>')
@permission_required('view_payments')
def admin_invoice(booking_id):
    obj_id = to_obj_id(booking_id)
    booking = bookings_col.find_one({'_id': obj_id}) if obj_id else None
    if not booking:
        flash('Booking not found.', 'danger')
        return redirect(url_for('admin_bookings'))
    customer = customers_col.find_one({'_id': booking.get('customer_id')})
    payments = list(payments_col.find({'booking_id': obj_id}).sort('paid_at', 1))
    paid_total = sum(parse_float(x.get('amount',0)) for x in payments)
    final_amount = parse_float(booking.get('negotiated_price',0))
    return render_template('invoice.html', booking=booking, customer=customer, payments=payments, paid_total=paid_total, final_amount=final_amount, due=final_amount-paid_total)


@app.route('/admin/invoice/<booking_id>/pdf')
@permission_required('view_payments')
def admin_invoice_pdf(booking_id):
    obj_id = to_obj_id(booking_id)
    booking = bookings_col.find_one({'_id': obj_id}) if obj_id else None
    if not booking:
        flash('Booking not found.', 'danger')
        return redirect(url_for('admin_bookings'))
    customer = customers_col.find_one({'_id': booking.get('customer_id')})
    payments = list(payments_col.find({'booking_id': obj_id}).sort('paid_at', 1))
    paid_total = sum(parse_float(x.get('amount', 0)) for x in payments)
    final_amount = parse_float(booking.get('negotiated_price', 0))
    due = final_amount - paid_total

    headers = ['Field', 'Value']
    rows = [
        ['Booking Code', booking.get('booking_code', '')],
        ['Customer', (customer or {}).get('name', booking.get('customer_name', ''))],
        ['Phone', booking.get('phone_number', '')],
        ['Route', f"{booking.get('pickup_location', '')} -> {booking.get('drop_location', '')}"],
        ['Trip Type', booking.get('trip_type', '')],
        ['Negotiated Price', str(final_amount)],
        ['Total Paid', str(paid_total)],
        ['Due', str(due)],
    ]
    for p in payments:
        rows.append(['Payment', f"{p.get('payment_type','')} | {p.get('amount',0)} | {p.get('payment_method','')} | {p.get('transaction_id','')}"])
    return build_pdf_table_response(f"invoice_{booking.get('booking_code','booking')}.pdf", 'Invoice / Trip Receipt', headers, rows)

@app.route('/admin/customers')
@permission_required('view_customers')
def admin_customers():
    q = request.args.get('q', '').strip()
    page, page_size = get_pagination_args()
    query = {}
    if q:
        query = {'$or': [
            {'name': {'$regex': q, '$options': 'i'}},
            {'phone': {'$regex': q, '$options': 'i'}},
            {'email': {'$regex': q, '$options': 'i'}},
            {'preferred_vehicle': {'$regex': q, '$options': 'i'}},
            {'notes': {'$regex': q, '$options': 'i'}},
        ]}
    total = customers_col.count_documents(query)
    skip = (page - 1) * page_size
    customers = list(customers_col.find(query).sort('created_at', -1).skip(skip).limit(page_size))
    return render_template(
        'admin_customers.html',
        customers=customers,
        q=q,
        pagination=pagination_meta(total, page, page_size),
    )

@app.route('/admin/requests')
@permission_required('view_requests')
def admin_requests():
    q = request.args.get('q', '').strip()
    driver_required_filter = request.args.get('driver_required', 'All').strip()
    page, page_size = get_pagination_args()
    filters = []
    if driver_required_filter and driver_required_filter != 'All':
        filters.append({'driver_required': driver_required_filter})
    if q:
        filters.append({'$or': [
            {'name': {'$regex': q, '$options': 'i'}},
            {'phone': {'$regex': q, '$options': 'i'}},
            {'pickup': {'$regex': q, '$options': 'i'}},
            {'drop': {'$regex': q, '$options': 'i'}},
            {'vehicle_type': {'$regex': q, '$options': 'i'}},
            {'notes': {'$regex': q, '$options': 'i'}},
        ]})
    query = {} if not filters else (filters[0] if len(filters) == 1 else {'$and': filters})
    total = requests_col.count_documents(query)
    skip = (page - 1) * page_size
    requests_rows = list(requests_col.find(query).sort('created_at', -1).skip(skip).limit(page_size))
    return render_template(
        'admin_requests.html',
        requests=requests_rows,
        q=q,
        driver_required_filter=driver_required_filter,
        pagination=pagination_meta(total, page, page_size),
    )

@app.route('/admin/analytics')
@admin_required
def admin_analytics():
    now = datetime.utcnow()
    start_month = datetime(now.year, now.month, 1)
    daily = list(payments_col.aggregate([{'$group': {'_id': {'$dateToString': {'format': '%Y-%m-%d', 'date': '$paid_at'}}, 'amount': {'$sum': '$amount'}}}, {'$sort': {'_id': 1}}]))
    monthly = list(payments_col.aggregate([{'$group': {'_id': {'$dateToString': {'format': '%Y-%m', 'date': '$paid_at'}}, 'amount': {'$sum': '$amount'}}}, {'$sort': {'_id': 1}}]))
    top_vehicle = list(bookings_col.aggregate([{'$match': {'status': 'Trip Completed'}}, {'$group': {'_id': '$vehicle_type', 'count': {'$sum': 1}}}, {'$sort': {'count': -1}}, {'$limit': 5}]))
    routes = list(bookings_col.aggregate([{'$match': {'status': 'Trip Completed'}}, {'$group': {'_id': {'pickup':'$pickup_location','drop':'$drop_location'}, 'revenue': {'$sum': '$negotiated_price'}}}, {'$sort': {'revenue': -1}}, {'$limit': 5}]))
    driver_perf = list(trips_col.aggregate([{'$group': {'_id': '$driver_id', 'trips': {'$sum': 1}}}, {'$sort': {'trips': -1}}, {'$limit': 5}]))
    dmap = {x['_id']: x.get('name','') for x in drivers_col.find({}, {'name':1})}
    for r in driver_perf: r['driver_name'] = dmap.get(r.get('_id'), 'Unassigned')
    vip_count = customers_col.count_documents({'$or': [{'vip_customer': True}, {'trips_completed': {'$gte': 5}}, {'total_spent': {'$gte': 100000}}]})
    return render_template('admin_analytics.html', daily_revenue=daily, monthly_revenue=monthly, top_vehicle=top_vehicle, profitable_route=routes, driver_perf=driver_perf, customer_growth=customers_col.count_documents({'created_at': {'$gte': start_month}}), vip_count=vip_count)

@app.route('/admin/export/<kind>')
@admin_required
def admin_export(kind):
    export_format = request.args.get('format', 'csv').lower()
    headers, rows = export_dataset(kind)
    if not headers:
        flash('Unknown export type.', 'danger')
        return redirect(url_for('admin_analytics'))
    if export_format == 'csv':
        return build_csv_response(kind, headers, rows)
    if export_format == 'xlsx':
        return build_xlsx_response(kind, headers, rows)
    if export_format == 'pdf':
        return build_pdf_table_response(f'{kind}_export.pdf', f'{kind.title()} Export', headers, rows)
    flash('Unsupported export format.', 'danger')
    return redirect(url_for('admin_analytics'))

@app.route('/driver/login', methods=['GET','POST'])
def driver_login():
    if request.method == 'POST':
        driver = drivers_col.find_one({'phone': request.form.get('phone','').strip()})
        if driver:
            session['driver_id'] = str(driver['_id'])
            return redirect(url_for('driver_dashboard'))
        flash('Driver phone not found.', 'danger')
    return render_template('driver_login.html')

@app.route('/driver/logout')
def driver_logout():
    session.pop('driver_id', None)
    return redirect(url_for('index'))

@app.route('/driver/dashboard')
@driver_required
def driver_dashboard():
    driver_id = to_obj_id(session.get('driver_id'))
    driver = drivers_col.find_one({'_id': driver_id})
    now = datetime.utcnow(); start_today = datetime(now.year, now.month, now.day); end_today = start_today + timedelta(days=1)
    trips = list(trips_col.find({'driver_id': driver_id, '$or': [{'start_time': {'$gte': start_today, '$lt': end_today}}, {'status': 'Trip Started'}]}).sort('start_time', 1))
    add_lookup_data(trips)
    return render_template('driver_dashboard.html', driver=driver, trips=trips, statuses=TRIP_STATUS)

@app.route('/driver/trips/<trip_id>/status', methods=['POST'])
@driver_required
def driver_trip_status(trip_id):
    obj_id = to_obj_id(trip_id)
    trip = trips_col.find_one({'_id': obj_id}) if obj_id else None
    if not trip: return redirect(url_for('driver_dashboard'))
    old_driver_id = trip.get('driver_id')
    old_vehicle_id = trip.get('vehicle_id')
    old_booking_id = trip.get('booking_id')
    status = request.form.get('status', 'Trip Started')
    trips_col.update_one({'_id': obj_id}, {'$set': {'status': status, 'updated_at': datetime.utcnow()}})
    refresh_booking_status_from_trips(old_booking_id)
    refresh_vehicle_status(old_vehicle_id)
    refresh_driver_status(old_driver_id)
    flash('Trip status updated.', 'success')
    return redirect(url_for('driver_dashboard'))

@app.route('/healthz')
def healthz():
    return {'status': 'ok'}, 200

if __name__ == '__main__':
    app.run(
        host='0.0.0.0',
        port=parse_int(os.getenv('PORT', '5000'), 5000),
        debug=is_debug,
    )
