import os
import re
import io
import json
import time
import base64
import hashlib
import urllib.request
import urllib.error
import secrets
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from flask import Flask, render_template_string, request, redirect, url_for, flash, send_file, jsonify
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager, UserMixin, login_user, login_required, logout_user, current_user
from werkzeug.security import generate_password_hash, check_password_hash
import pandas as pd
import matplotlib

# Fix for Matplotlib in Flask (Server Backend)
matplotlib.use('Agg')
import matplotlib.pyplot as plt

app = Flask(__name__)
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'AFM27SuperSecret2026')

# ---------------------------------------------------------
# VERCEL PATH FIX (Prevents 404 when Vercel rewrites to /app.py)
# ---------------------------------------------------------
class VercelPathFix:
    def __init__(self, wsgi_app):
        self.wsgi_app = wsgi_app

    def __call__(self, environ, start_response):
        path = environ.get('PATH_INFO', '')
        if path in ['/app.py', '/app', 'app.py']:
            matched = environ.get('HTTP_X_MATCHED_PATH') or environ.get('HTTP_X_FORWARDED_URI')
            if matched and matched not in ['/app.py', '/app', 'app.py']:
                environ['PATH_INFO'] = matched
            else:
                environ['PATH_INFO'] = '/'
        return self.wsgi_app(environ, start_response)

app.wsgi_app = VercelPathFix(app.wsgi_app)

# ---------------------------------------------------------
# 1. DATABASE CONFIGURATION
# ---------------------------------------------------------
database_url = os.environ.get('DATABASE_URL')
if database_url:
    if database_url.startswith("postgres://"):
        database_url = database_url.replace("postgres://", "postgresql+psycopg2://", 1)
    elif database_url.startswith("postgresql://") and not database_url.startswith("postgresql+"):
        database_url = database_url.replace("postgresql://", "postgresql+psycopg2://", 1)

app.config['SQLALCHEMY_DATABASE_URI'] = database_url or 'sqlite:///users.db'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

db = SQLAlchemy(app)
login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = 'login'

# ---------------------------------------------------------
# 2. LOAD DATA (CSV WITH ARABIC SUPPORT)
# ---------------------------------------------------------
try:
    sheet1_df = pd.read_csv("data1.csv", encoding='utf-8-sig')
    sheet2_df = pd.read_csv("data2.csv", encoding='utf-8-sig')
    
    # السطرين الجداد دول لتنظيف أسماء الأعمدة من أي مسافات مخفية
    sheet1_df.columns = sheet1_df.columns.str.strip()
    sheet2_df.columns = sheet2_df.columns.str.strip()
    
    # تنظيف الـ IDs
    sheet1_df['ID'] = sheet1_df['ID'].apply(lambda x: str(int(float(x))) if pd.notna(x) and str(x).strip() != '' else '').str.strip()
    sheet2_df['ID'] = sheet2_df['ID'].apply(lambda x: str(int(float(x))) if pd.notna(x) and str(x).strip() != '' else '').str.strip()

    # تحويل الأعمدة الرقمية من string لأرقام
    for col in sheet1_df.columns:
        if col not in ['ID', 'NAME', 'PERCENTAGE']:
            sheet1_df[col] = pd.to_numeric(sheet1_df[col], errors='coerce')
except Exception as e:
    print(f"Data Error: {e}")
    sheet1_df = pd.DataFrame()
    sheet2_df = pd.DataFrame()
def load_residency_data(base_name):
    base_dir = os.path.dirname(__file__) if '__file__' in globals() else '.'
    for ext in ['.csv', '.xlsx']:
        fpath = os.path.join(base_dir, f"{base_name}{ext}")
        if os.path.exists(fpath):
            try:
                if ext == '.csv':
                    return pd.read_csv(fpath, encoding='utf-8-sig')
                else:
                    return pd.read_excel(fpath)
            except Exception as err:
                print(f"Error loading {fpath}: {err}")
    return pd.DataFrame()

try:
    residency_24_df = load_residency_data("24")
    residency_25_df = load_residency_data("25")
    residency_26_df = load_residency_data("26")
except Exception as e:
    print(f"Residency Data Error: {e}")
    residency_24_df = pd.DataFrame()
    residency_25_df = pd.DataFrame()
    residency_26_df = pd.DataFrame()

# ---------------------------------------------------------
# 2B. RESIDENCY PREDICTION ENGINE (PORTED FROM PROJECT X)
# ---------------------------------------------------------
DEFAULT_HOSPITAL = 'المستشفى الرئيسي – الإسكندرية'

HOSPITAL_MAP = {
    'الطلبة':                          'مستشفى الطلبة',
    'مستشفى الطلبة':                   'مستشفى الطلبة',
    'طلبة الجامعة':                    'مستشفى الطلبة',
    'برج العرب':                       'برج العرب',
    'معهد بحوث':                       'معهد البحوث الطبية',
    'معهد البحوث':                     'معهد البحوث الطبية',
    'معهد البحوث الطبية':              'معهد البحوث الطبية',
    'معهد البحوث الطبية لأبحاث':       'معهد البحوث الطبية',
    'سموحة':                           'مستشفى سموحة',
    'مستشفى سموحة':                    'مستشفى سموحة',
    'المعهد العالي للصحة العامة':      'المعهد العالي للصحة العامة',
    'الرئيسي الجامعي':                 DEFAULT_HOSPITAL,
    'الشاطبي':                         DEFAULT_HOSPITAL,
    'شاطبي':                           DEFAULT_HOSPITAL,
    'الحضرة':                          DEFAULT_HOSPITAL,
    'كلية الطب':                       DEFAULT_HOSPITAL,
}

UNIT_TO_SPECIALTY = {
    'وحدة الغدد الصماء':                      'باطنة غدد',
    'وحدة الأمراض الروماتيزمية':               'باطنة روماتيزم',
    'وحدة الجهاز الهضمي':                     'باطنة جهاز هضمي',
    'وحدة أمراض الكبد والمرارة والبنكرياس':    'باطنة كبد',
    'وحدة السكر والميتابوليزم':                'باطنة سكر',
    'وحدة أمراض وزراعة الكلى':                'باطنة كلى',
    'وحدة أمراض الدم':                        'باطنة دم',
    'وحدة طب المسنين':                        'باطنة مسنين',
    'وحدة الجهاز الهضمي العلوي والكبد ب':     'جراحة جهاز هضمي',
    'وحدة الجهاز الهضمي العلوي والكبد':       'جراحة جهاز هضمي',
    'وحدة جراحة الأورام':                     'جراحة أورام',
    'وحدة جراحة الأوعية الدموية':             'جراحة أوعية',
    'وحدة جراحة الرأس والعنق':                'جراحة رأس وعنق',
    'وحدة جراحة الشرج والقولون':              'جراحة شرج وقولون',
}

NON_HOSPITAL_MAP = {
    'باثولوجي':                                    'باثولوجي',
    'وراثة':                                        'وراثة',
    'قسم طب الأطفال':                              None,
    'ادارة المستشفيات':                             'ادارة مستشفيات',
    'الادارة والتخطيط والسياسة الصحية':            'ادارة صحية',
    'طب صناعات':                                    'طب صناعات',
    'صحة عامة':                                     'صحة عامة',
    'صحة الام والطفل':                              'صحة أم وطفل',
    'صحة المسنين':                                  'صحة مسنين',
}

SPECIALTY_NORM = {
    'القلب والأوعية الدموية':                       'قلب وأوعية دموية',
    'أمراض القلب والأوعية الدموية':                'قلب وأوعية دموية',
    'طب الأطفال':                                   'أطفال',
    'جراحة الأطفال':                                'جراحة أطفال',
    'العناية المركزة للأطفال بجراحة الأطفال':      'عناية جراحة أطفال',
    'العناية المركزة للأطفال بجراحة المخ والأعصاب': 'عناية مخ وأعصاب',
    'جراحة العظام والإصابات':                      'جراحة عظام',
    'جراحة العظام والاصابات':                      'جراحة عظام',
    'جراحة القلب والصدر':                          'جراحة قلب وصدر',
    'الجراحة العامة':                               'جراحة',
    'الجراحة التجريبية والاكلينيكية':              'جراحة',
    'الباطنة العامة':                               'باطنة',
    'الباطنة التجريبية والاكلينيكية':              'باطنة',
    'الباطنه التجريبية والاكلينيكية':              'باطنة',
    'الباطنة':                                      'باطنة',
    'أمراض الدم':                                   'باطنة دم',
    'أمراض النساء والتوليد':                       'نسا وتوليد',
    'الأمراض الجلدية والتناسلية وأمراض الذكورة':   'جلدية',
    'الأمراض الصدرية':                             'صدرية',
    'الأنف والأذن والحنجرة':                       'أنف وأذن وحنجرة',
    'الانف والاذن والحنجرة':                       'أنف وأذن وحنجرة',
    'الروماتيزم والتأهيل والطب الطبيعي':           'طب طبيعي',
    'التخدير والعناية المركزة الجراحية':           'تخدير وعناية',
    'التخدير وعلاج الألم':                         'تخدير',
    'التخدير وعلاج الالم':                         'تخدير',
    'أمراض المخ والأعصاب والطب النفسي':            'نفسية وعصبية',
    'جراحة المخ والاعصاب':                         'جراحة مخ وأعصاب',
    'الأشعة التشخيصية':                            'أشعة تشخيصية',
    'الاشعة التشخيصية':                            'أشعة تشخيصية',
    'الأشعة التشخيصية والتداخلية':                 'أشعة',
    'الاشعة التشخيصية والتداخلية':                 'أشعة',
    'علاج الأورام والطب النووى':                   'علاج الأورام والطب النووي',
    'علاج ابحاث الأورام':                          'علاج الأورام والطب النووي',
    'جراحة المسالك البولية':                       'جراحة مسالك',
    'جراحة المسالك':                               'جراحة مسالك',
    'جراحة التجميل':                               'جراحة تجميل',
    'الطب الشرعي':                                 'طب شرعي',
    'طب الطوارئ':                                  'طوارئ',
    'طب الطوارئ والاصابات':                        'طوارئ',
    'طب المجتمع':                                  'طب مجتمع',
    'الباثولوجيا':                                  'باثولوجي',
    'الباثولوجيا الإكلينيكية':                     'كلينيكال باثولوجي',
    'الباثولوجيا الاكلينيكية':                     'كلينيكال باثولوجي',
    'التشريح':                                      'اناتومي',
    'الفارماكولوجي':                                'فارما',
    'الفسيولوجيا':                                  'فسيولوجي',
    'الميكروبيولوجيا':                              'ميكروبيولوجي',
    'الاحياء الدقيقة':                              'ميكروبيولوجي',
    'الهستولوجيا':                                  'هستولوجي',
    'الكيمياء الحيوية':                             'بايوكيمستري',
    'الطفيليات':                                    'باراسيتولوجي',
    'الوراثة الانسانية':                            'وراثة',
    'المعلوماتية الحيوية الطبية والاحصاء الطبي':    'بيوانفورماتيكس',
    'الاحصاءات الحيوية':                            'احصاء حيوي',
    'الوبائيات':                                    'صحة عامة',
    'التغذية':                                      'تغذية',
    'التعليم الطبي':                                'تعليم طبي',
    'الادارة الصحية والعلوم السلوكية':              'ادارة مستشفيات',
    'صحة الاسرة':                                   'صحة الاسرة',
    'الأمراض الجلدية والتناسلية':                   'جلدية',
    'المخ والأعصاب والطب النفسي':                    'نفسية وعصبية',
    'باطنة عامة':                                    'باطنة',
    'باطنة عامة وحدة أمراض الدم':                    'باطنة دم',
    'وحدة أمراض الدم':                               'باطنة دم',
    'باطنة عامة وحدة الأمراض الروماتيزمية':           'باطنة روماتيزم',
    'باطنة عامة وحدة الجهاز الهضمي':                 'باطنة جهاز هضمي',
    'باطنة عامة وحدة السكر والميتابوليزم':           'باطنة سكر',
    'باطنة عامة وحدة الغدد':                         'باطنة غدد',
    'باطنة عامة وحدة الكبد والمرارة':                'باطنة كبد',
    'باطنة عامة وحدة الكلى':                         'باطنة كلى',
    'باطنة وحدة أمراض الكلى':                        'باطنة كلى',
    'وحدة أمراض الكلى':                              'باطنة كلى',
    'باطنة عامة وحدة طب المسنين':                    'باطنة مسنين',
    'تخدير وعناية مركزة جراحية':                     'تخدير وعناية',
    'تخدير وعناية مركزة جراحية وعلاج الألم':         'تخدير وعناية',
    'تشريح':                                         'اناتومي',
    'جراحة الأوعية الدموية':                         'جراحة أوعية',
    'جراحة العظام':                                  'جراحة عظام',
    'جراحة المخ والأعصاب':                           'جراحة مخ وأعصاب',
    'جراحة تجريبية':                                 'جراحة',
    'جراحة عامة':                                    'جراحة',
    'جراحة عامة وحدة الأوعية الدموية':               'جراحة أوعية',
    'جراحة عامة وحدة التجميل':                       'جراحة تجميل',
    'جراحة عامة وحدة جراحة التجميل':                 'جراحة تجميل',
    'جراحة عامة وحدة الجهاز الهضمي والكبد أ (Hepatobiliary)': 'جراحة كبد ومرارة',
    'جراحة عامة وحدة الجهاز الهضمي والكبد ب (GIT)':  'جراحة جهاز هضمي',
    'جراحة عامة وحدة الجهاز هضمي والكبد ب (GIT)':    'جراحة جهاز هضمي',
    'جراحة عامة وحدة الرأس والعنق':                  'جراحة رأس وعنق',
    'جراحة عامة وحدة الشرج والقولون':                'جراحة شرج وقولون',
    'جراحة عامة وحدة جراحة الأطفال':                 'جراحة أطفال',
    'جراحة عامة وحدة جراحة الأورام':                 'جراحة أورام',
    'طب الطوارئ والإصابات':                          'طوارئ',
    'طب المجتمع - الصحة العامة':                     'صحة عامة',
    'طب المجتمع - صحة عامة':                         'صحة عامة',
    'طب المجتمع - طب الصناعات':                       'طب صناعات',
    'طفيليات/باراسايتولوجي':                          'باراسيتولوجي',
    'طفيليات/باراسيتولوجي':                           'باراسيتولوجي',
    'علاج الأورام':                                  'علاج الأورام والطب النووي',
    'فارماكولوجي':                                   'فارما',
    'كيمياء حيوية':                                  'بايوكيمستري',
    'مايكروبايولوجي':                                'ميكروبيولوجي',
    'هيستولوجي':                                     'هستولوجي',
    'وحدة العناية المركزة بجراحة الأطفال':           'عناية جراحة أطفال',
    'وحدة العناية المركزة بجراحة المخ والأعصاب أطفال': 'عناية مخ وأعصاب',
    'وحدة العناية المركزة لجراحة المخ والأعصاب أطفال': 'عناية مخ وأعصاب',
    'باثولوجية كيميائية':                            'الباثولوجية الكيميائية',
}


def _clean_cell(val):
    if pd.isna(val):
        return ''
    return str(val).strip()


def _parse_rank(val):
    s = _clean_cell(val)
    if not s or s == '-':
        return None
    try:
        return int(float(s))
    except (ValueError, TypeError):
        return None


def _normalize_specialty(raw: str) -> str:
    cleaned = re.sub(r'\s+', ' ', str(raw).strip())
    return SPECIALTY_NORM.get(cleaned, cleaned)


def get_canonical_entry(raw_name: str, raw_hospital: str = None):
    raw = str(raw_name).strip()

    if raw_hospital is not None:
        hosp_clean = str(raw_hospital).strip()
        hospital = (
            DEFAULT_HOSPITAL
            if (not hosp_clean or hosp_clean == '-')
            else HOSPITAL_MAP.get(hosp_clean, hosp_clean)
        )
        return _normalize_specialty(raw), hospital

    unit_m = re.search(r'\(([^)]*وحدة[^)]*)\)', raw)
    if unit_m:
        unit_text = unit_m.group(1).strip()
        for key, canonical in UNIT_TO_SPECIALTY.items():
            if key in unit_text:
                return canonical, DEFAULT_HOSPITAL
        base = re.sub(r'\s*\([^)]+\)', '', raw).strip()
        return _normalize_specialty(base), DEFAULT_HOSPITAL

    paren_m = re.match(r'^(.*?)\s*\(([^)]+)\)\s*$', raw)
    if paren_m:
        base_part = paren_m.group(1).strip()
        paren_part = paren_m.group(2).strip()

        if paren_part in NON_HOSPITAL_MAP:
            override = NON_HOSPITAL_MAP[paren_part]
            if override is None:
                return _normalize_specialty(base_part), DEFAULT_HOSPITAL
            return override, DEFAULT_HOSPITAL

        hospital = HOSPITAL_MAP.get(paren_part, paren_part)
        return _normalize_specialty(base_part), hospital

    return _normalize_specialty(raw), DEFAULT_HOSPITAL


def _normalize_26_row(row):
    rank_num = _parse_rank(row.get('RANK', ''))
    res_raw = _clean_cell(row.get('RESIDENCY', ''))
    hosp_raw = _clean_cell(row.get('HOSPITAL', ''))
    status_raw = _clean_cell(row.get('STATUS', ''))
    waiting_raw = _clean_cell(row.get('WAITING', ''))
    notes_raw = _clean_cell(row.get('NOTES', ''))

    has_residency = bool(res_raw and res_raw != '-' and res_raw.lower() != 'nan')
    if status_raw == 'بوست':
        status = 'بوست'
        residency_display = res_raw if has_residency else '-'
    elif has_residency:
        status = 'بدون بوست'
        residency_display = res_raw
    elif waiting_raw == 'Waiting':
        status = 'ويتنج'
        residency_display = 'ويتنج'
    else:
        status = 'لم يحضر'
        residency_display = 'لم يحضر'

    hospital_display = hosp_raw if (hosp_raw and hosp_raw != '-' and hosp_raw.lower() != 'nan') else '-'
    notes_display = notes_raw if (notes_raw and notes_raw != '-' and notes_raw.lower() != 'nan') else ''

    return {
        'RANK': str(rank_num) if rank_num is not None else '-',
        'RESIDENCY': residency_display,
        'HOSPITAL': hospital_display,
        'STATUS': status,
        'NOTES': notes_display,
        '_raw_residency': res_raw if has_residency else '',
        '_raw_hospital': hosp_raw,
    }


def _build_records(df24, df25, df26=None):
    records = []
    for year, df in [('2024', df24), ('2025', df25)]:
        if df is None or df.empty:
            continue
        for _, row in df.iterrows():
            rank_num = _parse_rank(row.get('RANK', ''))
            if rank_num is None:
                continue
            residency = _clean_cell(row.get('RESIDENCY', ''))
            if not residency or residency.lower() == 'nan':
                continue
            status = _clean_cell(row.get('STATUS', ''))
            specialty, hospital = get_canonical_entry(residency)
            records.append({
                'year': year,
                'rank': rank_num,
                'specialty': specialty,
                'hospital': hospital,
                'is_post': status == 'بوست',
                'status': status,
            })

    if df26 is not None and not df26.empty:
        for _, row in df26.iterrows():
            norm = _normalize_26_row(row)
            rank_num = _parse_rank(norm['RANK'])
            if rank_num is None or not norm['_raw_residency']:
                continue
            specialty, hospital = get_canonical_entry(norm['_raw_residency'], norm['_raw_hospital'])
            status = norm['STATUS']
            records.append({
                'year': '2026',
                'rank': rank_num,
                'specialty': specialty,
                'hospital': hospital,
                'is_post': status == 'بوست',
                'status': status,
            })

    return records


def _calc_probability(student_rank, min_rank, max_rank):
    if max_rank == 0:
        return 5
    if student_rank <= min_rank:
        return 95
    if student_rank > max_rank * 1.3:
        return 3
    if student_rank > max_rank:
        excess = student_rank - max_rank
        buffer = max_rank * 0.3
        return max(4, int(30 * (1 - excess / buffer)))
    span = max_rank - min_rank
    if span == 0:
        return 90
    pos = student_rank - min_rank
    return max(30, int(95 - 65 * pos / span))


def get_summary_top3(post_preds):
    if not post_preds:
        return []
    max_min_rank = max(p['min_rank'] for p in post_preds) or 1
    scored = []
    for p in post_preds:
        prob_norm = p['probability'] / 100
        prestige = 0.15 + 0.85 * (1 - p['min_rank'] / max_min_rank)
        score = prob_norm * prestige
        scored.append((score, p))
    scored.sort(key=lambda x: -x[0])
    return [p for _, p in scored[:3]]


def get_residency_predictions(student_rank: int, df24, df25, df26=None):
    records = _build_records(df24, df25, df26)
    valid = [r for r in records if r['status'] in ('بوست', 'بدون بوست')]

    groups = defaultdict(list)
    for r in valid:
        groups[(r['specialty'], r['hospital'], r['is_post'])].append(r)

    post_list, nopost_list = [], []
    for (specialty, hospital, is_post), grp in groups.items():
        ranks = [r['rank'] for r in grp]
        min_rank = min(ranks)
        max_rank = max(ranks)
        years = sorted(set(r['year'] for r in grp))
        prob = _calc_probability(student_rank, min_rank, max_rank)

        entry = {
            'specialty': specialty,
            'hospital': hospital,
            'is_post': is_post,
            'probability': prob,
            'min_rank': min_rank,
            'max_rank': max_rank,
            'years': years,
            'sample_size': len(grp),
        }
        (post_list if is_post else nopost_list).append(entry)

    post_list.sort(key=lambda x: (-x['probability'], x['min_rank']))
    nopost_list.sort(key=lambda x: (-x['probability'], x['min_rank']))
    return post_list, nopost_list
#---------------------------------------------------------
# 3. DATABASE MODELS
# ---------------------------------------------------------
class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.String(50), unique=True, nullable=False)
    password = db.Column(db.String(255), nullable=False)
    is_admin = db.Column(db.Boolean, default=False)
    has_paid = db.Column(db.Boolean, default=False)

class Payment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'))
    status = db.Column(db.String(20), default='Pending')
    user = db.relationship('User', backref='payments')

class PreApproved(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.String(50), unique=True, nullable=False)

class PaymentSubmission(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    amount_egp = db.Column(db.Float, default=0.0)
    expected_amount_egp = db.Column(db.Float, default=80.0)
    reference_number = db.Column(db.String(64), unique=True, nullable=True, index=True)
    image_sha256 = db.Column(db.String(64), unique=True, nullable=False, index=True)
    image_data_url = db.Column(db.Text, nullable=False)
    sender_info = db.Column(db.String(240), nullable=True)
    receiver_matched = db.Column(db.Boolean, default=False)
    transfer_date = db.Column(db.String(120), nullable=True)
    status = db.Column(db.String(30), default='pending_review', index=True)
    ai_confidence = db.Column(db.Integer, default=0)
    ai_reason = db.Column(db.String(500), nullable=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    user = db.relationship('User', backref='payment_submissions')

class PasswordResetToken(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    token = db.Column(db.String(96), unique=True, nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    expires_at = db.Column(db.DateTime, nullable=False)
    used_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    user = db.relationship('User', backref='reset_tokens')

# Ensure tables exist safely (non-fatal if DB is temporarily unreachable on cold start)
try:
    with app.app_context():
        db.create_all()
except Exception as _db_init_err:
    print(f"DB init warning: {_db_init_err}")

# ---------------------------------------------------------
# 3A. TELEGRAM BOT & STUDENT HELPERS
# ---------------------------------------------------------
def _get_student_name(student_id):
    try:
        sid = str(int(float(student_id)))
    except Exception:
        sid = str(student_id or '').strip()
    if not sheet1_df.empty and sid:
        m = sheet1_df[sheet1_df['ID'] == sid]
        if not m.empty:
            nm = m.iloc[0].get('NAME')
            if pd.notna(nm) and str(nm).strip():
                return str(nm).strip()
    return 'Unknown'

def _external_https_url(endpoint, **values):
    url = url_for(endpoint, _external=True, **values)
    proto = request.headers.get('X-Forwarded-Proto', '')
    if proto == 'https' and url.startswith('http://'):
        url = 'https://' + url[len('http://'):]
    return url

def _telegram_config():
    token = os.environ.get('TELEGRAM_BOT_TOKEN', '').strip()
    chat_id = os.environ.get('TELEGRAM_ADMIN_CHAT_ID', '').strip()
    return token, chat_id

def _telegram_api_json(method, payload):
    token, _ = _telegram_config()
    if not token:
        return None
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(
        url,
        data=data,
        headers={'Content-Type': 'application/json'},
        method='POST',
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return json.loads(resp.read().decode('utf-8', errors='replace'))
    except Exception as err:
        print(f"Telegram API error ({method}): {err}")
        return None

def _telegram_send_photo(chat_id, image_bytes, mime_type, caption, reply_markup=None):
    token, _ = _telegram_config()
    if not token or not chat_id:
        return None
    boundary = f"----CliniQBoundary{secrets.token_hex(8)}"
    ext = 'png' if 'png' in (mime_type or '') else ('webp' if 'webp' in (mime_type or '') else 'jpg')
    parts = []

    def add_field(name, value):
        parts.append(f"--{boundary}\r\n".encode('utf-8'))
        parts.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode('utf-8'))
        parts.append(str(value).encode('utf-8'))
        parts.append(b"\r\n")

    add_field('chat_id', chat_id)
    add_field('caption', caption[:1000])
    if reply_markup is not None:
        add_field('reply_markup', json.dumps(reply_markup))

    parts.append(f"--{boundary}\r\n".encode('utf-8'))
    parts.append(f'Content-Disposition: form-data; name="photo"; filename="receipt.{ext}"\r\n'.encode('utf-8'))
    parts.append(f"Content-Type: {mime_type or 'image/jpeg'}\r\n\r\n".encode('utf-8'))
    parts.append(image_bytes)
    parts.append(f"\r\n--{boundary}--\r\n".encode('utf-8'))

    body = b''.join(parts)
    url = f"https://api.telegram.org/bot{token}/sendPhoto"
    req = urllib.request.Request(
        url,
        data=body,
        headers={'Content-Type': f'multipart/form-data; boundary={boundary}'},
        method='POST',
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            return json.loads(resp.read().decode('utf-8', errors='replace'))
    except Exception as err:
        print(f"Telegram sendPhoto error: {err}")
        fallback_payload = {'chat_id': chat_id, 'text': caption[:4000]}
        if reply_markup is not None:
            fallback_payload['reply_markup'] = reply_markup
        return _telegram_api_json('sendMessage', fallback_payload)

def notify_telegram_payment(sub, user, image_bytes, mime_type):
    token, admin_chat_id = _telegram_config()
    if not token or not admin_chat_id:
        return
    try:
        student_name = _get_student_name(user.student_id)
        status_label = {
            'approved': 'Auto-Approved Subscription',
            'flagged': 'Action Required: FLAGGED',
            'pending_review': 'Action Required: PENDING REVIEW',
        }.get(sub.status, sub.status.upper())

        caption = (
            f"[CliniQ Ranking] {status_label}\n"
            f"Submission ID: {sub.id}\n"
            f"Student ID: {user.student_id}\n"
            f"Name: {student_name}\n"
            f"Amount: {sub.amount_egp:g} / {sub.expected_amount_egp:g} EGP\n"
            f"Reference: {sub.reference_number or 'N/A'}\n"
            f"AI Confidence: {sub.ai_confidence}%\n"
            f"Reason: {sub.ai_reason or 'N/A'}"
        )

        reply_markup = None
        if sub.status in ('pending_review', 'flagged'):
            reply_markup = {
                'inline_keyboard': [[
                    {'text': 'Approve and Activate', 'callback_data': f'approve:{sub.id}'},
                    {'text': 'Reject', 'callback_data': f'reject:{sub.id}'},
                ]]
            }

        _telegram_send_photo(admin_chat_id, image_bytes, mime_type, caption, reply_markup=reply_markup)
    except Exception as err:
        print(f"Telegram notify error: {err}")

_REVENUE_BUTTON_TEXT = 'إيرادات الموقع'

_REVENUE_REPLY_KEYBOARD = {
    'keyboard': [[{'text': _REVENUE_BUTTON_TEXT}]],
    'resize_keyboard': True,
    'is_persistent': True,
}

_REVENUE_INLINE_KEYBOARD = {
    'inline_keyboard': [[{'text': 'تحديث الإيرادات', 'callback_data': 'revenue:refresh'}]]
}

def _build_revenue_report():
    eg_tz = timezone(timedelta(hours=2))
    now_eg = datetime.now(eg_tz)
    today_start_eg = now_eg.replace(hour=0, minute=0, second=0, microsecond=0)
    today_start_utc = today_start_eg.astimezone(timezone.utc)

    approved_subs = PaymentSubmission.query.filter_by(status='approved').all()
    today_total = 0.0
    today_count = 0
    all_time_total = 0.0
    all_time_count = len(approved_subs)

    for sub in approved_subs:
        amt = float(sub.amount_egp) if (sub.amount_egp and sub.amount_egp > 0) else float(sub.expected_amount_egp or PAYMENT_PRICE_EGP)
        all_time_total += amt
        created = sub.created_at
        if created is not None:
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            if created >= today_start_utc:
                today_total += amt
                today_count += 1

    pending_count = PaymentSubmission.query.filter(
        PaymentSubmission.status.in_(['pending_review', 'flagged'])
    ).count()
    total_paid_users = User.query.filter_by(has_paid=True, is_admin=False).count()

    return (
        f"[CliniQ Ranking] تقرير الإيرادات\n"
        f"التاريخ: {now_eg.strftime('%Y-%m-%d')} | الساعة: {now_eg.strftime('%H:%M')} (توقيت مصر)\n"
        f"------------------------\n"
        f"النهاردة: {today_total:g} ج.م ({today_count} مشترك)\n"
        f"الإجمالي من الإيصالات: {all_time_total:g} ج.م ({all_time_count} إيصال مقبول)\n"
        f"إجمالي الحسابات المفعلة: {total_paid_users} طالب\n"
        f"إيصالات بانتظار المراجعة: {pending_count}"
    )

# ---------------------------------------------------------
# 3B. AUTOMATIC AI PAYMENT VERIFICATION (PORTED FROM FAMILY MEDICINE QBANK)
# ---------------------------------------------------------
PAYMENT_PRICE_EGP = 80
PAYMENT_ORIGINAL_PRICE_EGP = 100
INSTAPAY_LINK = "https://ipn.eg/S/abdohamdi6/instapay/4owLr3"
INSTAPAY_IPA = "abdohamdi6@instapay"
INSTAPAY_PHONE = "01120646338"
INSTAPAY_MASKED_PREFIX = "abdelrahman h"
VFCASH_NUMBER = "01002180473"
VFCASH_LINK = "http://vf.eg/vfcash?id=mt&qrId=oy3Hcx"

_gemini_key_index = 0
_upload_timestamps = {}
_UPLOAD_WINDOW_SECONDS = 3600
_MAX_UPLOADS_PER_HOUR = 6

def _resolve_gemini_keys():
    raw_keys = []
    multi = os.environ.get('GEMINI_API_KEYS', '')
    if multi:
        raw_keys.extend(re.split(r'[\s,;]+', multi))
    single = os.environ.get('GEMINI_API_KEY', '')
    if single:
        raw_keys.append(single)
    seen = set()
    out = []
    for k in raw_keys:
        k = k.strip()
        if k and k not in seen:
            seen.add(k)
            out.append(k)
    return out

def _normalize_digits(raw):
    if not raw:
        return ''
    arabic_digits = str.maketrans('٠١٢٣٤٥٦٧٨٩', '0123456789')
    return re.sub(r'[^0-9]', '', str(raw).translate(arabic_digits))

def _matches_expected_receiver(receiver_text):
    if not receiver_text:
        return False
    norm = re.sub(r'\s+', ' ', str(receiver_text).lower()).strip()
    digits = _normalize_digits(receiver_text)
    if (
        INSTAPAY_PHONE in digits
        or f"2{INSTAPAY_PHONE}" in digits
        or VFCASH_NUMBER in digits
        or f"2{VFCASH_NUMBER}" in digits
    ):
        return True
    if INSTAPAY_IPA in norm or 'abdohamdi6' in norm:
        return True
    if (
        INSTAPAY_MASKED_PREFIX in norm
        or 'abdelrahman hamdy' in norm
        or 'عبدالرحمن حمدي' in norm
        or 'عبد الرحمن حمدي' in norm
    ):
        return True
    return False

def _has_explicit_different_receiver(receiver_text):
    if not receiver_text:
        return False
    norm = str(receiver_text).lower().strip()
    digits = _normalize_digits(receiver_text)
    has_other_ipa = bool(re.search(r'[a-z0-9._-]+@instapay', norm)) and ('abdohamdi6' not in norm)
    m = re.search(r'01[0125]\d{8}', digits)
    has_other_phone = bool(m and m.group(0) not in (INSTAPAY_PHONE, VFCASH_NUMBER))
    return has_other_ipa or has_other_phone

def _enforce_upload_rate_limit(user_id):
    now = time.time()
    recent = [t for t in _upload_timestamps.get(user_id, []) if now - t < _UPLOAD_WINDOW_SECONDS]
    if len(recent) >= _MAX_UPLOADS_PER_HOUR:
        return False
    recent.append(now)
    _upload_timestamps[user_id] = recent
    return True

def _parse_data_url(data_url):
    if not isinstance(data_url, str):
        raise ValueError('صيغة الصورة غير مدعومة. يرجى رفع صورة PNG أو JPG أو WebP.')
    m = re.match(r'^data:(image/(?:png|jpeg|jpg|webp));base64,([A-Za-z0-9+/=]+)$', data_url.strip(), re.I)
    if not m:
        raise ValueError('صيغة الصورة غير مدعومة. يرجى رفع صورة PNG أو JPG أو WebP.')
    mime_type = m.group(1).lower()
    if mime_type == 'image/jpg':
        mime_type = 'image/jpeg'
    b64 = m.group(2)
    try:
        buf = base64.b64decode(b64, validate=True)
    except Exception:
        raise ValueError('بيانات الصورة غير صالحة.')
    if len(buf) < 1024 or len(buf) > 1_600_000:
        raise ValueError('حجم الصورة غير مناسب (يجب أن يكون أقل من 1.5 ميجابايت).')
    return mime_type, buf, b64

def _parse_iso_datetime(iso_str):
    if not iso_str:
        return None
    s = str(iso_str).strip()
    if s.endswith('Z'):
        s = s[:-1] + '+00:00'
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None

def evaluate_instapay_extraction(raw, expected_amount_egp=PAYMENT_PRICE_EGP, max_age_days=45, now=None):
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    ref_digits = _normalize_digits(raw.get('referenceNumber', ''))
    valid_ref = ref_digits if 8 <= len(ref_digits) <= 22 else None

    receiver_text = str(raw.get('receiverText') or '')
    receiver_matched = (
        (bool(raw.get('receiverMatched')) and not _has_explicit_different_receiver(receiver_text))
        or _matches_expected_receiver(receiver_text)
    )

    try:
        amount_egp = float(raw.get('amountEgp') or 0)
        if amount_egp != amount_egp:  # NaN check
            amount_egp = 0.0
    except Exception:
        amount_egp = 0.0

    fees_raw = raw.get('feesEgp')
    fees_egp = None
    if fees_raw is not None:
        try:
            f = float(fees_raw)
            if f == f and f >= 0:
                fees_egp = f
        except Exception:
            fees_egp = None

    total_raw = raw.get('totalAmountEgp')
    total_amount_egp = None
    if total_raw is not None:
        try:
            t = float(total_raw)
            if t == t and t > 0:
                total_amount_egp = t
        except Exception:
            total_amount_egp = None

    try:
        conf_val = float(raw.get('confidence') or 0)
        confidence = max(0, min(100, int(round(conf_val))))
    except Exception:
        confidence = 0

    tamper_reasons = [str(s).strip() for s in (raw.get('tamperSignals') or []) if str(s).strip()]

    # Deterministic math check: on InstaPay receipts showing both Fees and Total Amount,
    # Total Amount must equal Transfer Amount + Fees (e.g. 80 + 0.5 = 80.5, never 80).
    if (
        amount_egp > 0
        and fees_egp is not None
        and total_amount_egp is not None
        and abs(amount_egp + fees_egp - total_amount_egp) > 0.15
    ):
        tamper_reasons.append(
            f"عدم تطابق حسابي بالإيصال: مبلغ التحويل ({amount_egp}) + الرسوم ({fees_egp}) لا يساوي الإجمالي ({total_amount_egp})"
        )

    tampered = bool(raw.get('isTamperedOrSuspicious')) or len(tamper_reasons) > 0
    is_receipt = bool(raw.get('isInstaPayReceipt'))
    is_success = bool(raw.get('isSuccessScreen'))
    raw_reason = str(raw.get('reason') or '').strip()

    if not is_receipt and confidence >= 70:
        return {
            'decision': 'rejected',
            'reference_number': valid_ref,
            'receiver_matched': receiver_matched,
            'amount_egp': amount_egp,
            'fees_egp': fees_egp,
            'total_amount_egp': total_amount_egp,
            'tampered': False,
            'tamper_reasons': [],
            'confidence': confidence,
            'reason': raw_reason or 'الصورة المرفوعة ليست إيصال تحويل InstaPay أو Vodafone Cash واضحاً.',
        }

    if tampered:
        return {
            'decision': 'flagged',
            'reference_number': valid_ref,
            'receiver_matched': receiver_matched,
            'amount_egp': amount_egp,
            'fees_egp': fees_egp,
            'total_amount_egp': total_amount_egp,
            'tampered': True,
            'tamper_reasons': tamper_reasons or [raw_reason or 'تم رصد علامات تعديل أو تلاعب في أرقام/خطوط الإيصال.'],
            'confidence': confidence,
            'reason': (tamper_reasons[0] if tamper_reasons else raw_reason) or 'تم رصد علامات تعديل أو عدم تطابق في بيانات الإيصال — محول للمراجعة.',
        }

    if not is_success and confidence >= 75:
        return {
            'decision': 'rejected',
            'reference_number': valid_ref,
            'receiver_matched': receiver_matched,
            'amount_egp': amount_egp,
            'fees_egp': fees_egp,
            'total_amount_egp': total_amount_egp,
            'tampered': False,
            'tamper_reasons': [],
            'confidence': confidence,
            'reason': raw_reason or 'الصورة لا تُظهر شاشة إتمام التحويل بنجاح (تمت العملية بنجاح). يرجى رفع الإيصال النهائي.',
        }

    if amount_egp > 0 and amount_egp < expected_amount_egp:
        return {
            'decision': 'rejected',
            'reference_number': valid_ref,
            'receiver_matched': receiver_matched,
            'amount_egp': amount_egp,
            'fees_egp': fees_egp,
            'total_amount_egp': total_amount_egp,
            'tampered': False,
            'tamper_reasons': [],
            'confidence': confidence,
            'reason': f'المبلغ الظاهر ({amount_egp:g} ج.م) أقل من قيمة الاشتراك المطلوبة ({expected_amount_egp:g} ج.م).',
        }

    if not receiver_matched and _has_explicit_different_receiver(receiver_text) and confidence >= 75:
        return {
            'decision': 'rejected',
            'reference_number': valid_ref,
            'receiver_matched': False,
            'amount_egp': amount_egp,
            'fees_egp': fees_egp,
            'total_amount_egp': total_amount_egp,
            'tampered': False,
            'tamper_reasons': [],
            'confidence': confidence,
            'reason': f'التحويل في الإيصال موجّه إلى مستلم مختلف وليس {INSTAPAY_IPA} أو {VFCASH_NUMBER}.',
        }

    date_ok = True
    date_flag_reason = ''
    transfer_dt = _parse_iso_datetime(raw.get('transferDateIso'))
    if transfer_dt is not None:
        age_days = (now - transfer_dt).total_seconds() / 86400.0
        transfer_date_raw = str(raw.get('transferDateRaw') or raw.get('transferDateIso') or '')
        if age_days > max_age_days:
            date_ok = False
            date_flag_reason = f'تاريخ الإيصال قديم ({transfer_date_raw}) ويحتاج مراجعة سريعة.'
        elif age_days < -2:
            date_ok = False
            date_flag_reason = f'تاريخ الإيصال غير منطقي ({transfer_date_raw}) ويحتاج مراجعة.'

    if (
        is_receipt
        and is_success
        and not tampered
        and receiver_matched
        and amount_egp >= expected_amount_egp
        and confidence >= 85
        and date_ok
    ):
        return {
            'decision': 'approved',
            'reference_number': valid_ref,
            'receiver_matched': True,
            'amount_egp': amount_egp,
            'fees_egp': fees_egp,
            'total_amount_egp': total_amount_egp,
            'tampered': False,
            'tamper_reasons': [],
            'confidence': confidence,
            'reason': raw_reason or 'تم التحقق من إيصال التحويل تلقائياً وتفعيل الحساب بنجاح.',
        }

    fallback_reason = (
        date_flag_reason
        or ('بيانات المستلم في الإيصال غير واضحة وتحتاج مراجعة سريعة من الإدارة.' if not receiver_matched else '')
        or raw_reason
        or 'الصورة بحاجة لمراجعة سريعة من الإدارة للتأكيد.'
    )
    return {
        'decision': 'pending_review',
        'reference_number': valid_ref,
        'receiver_matched': receiver_matched,
        'amount_egp': amount_egp,
        'fees_egp': fees_egp,
        'total_amount_egp': total_amount_egp,
        'tampered': False,
        'tamper_reasons': [],
        'confidence': confidence,
        'reason': fallback_reason,
    }

def verify_instapay_receipt_image(image_base64, mime_type, expected_amount_egp=PAYMENT_PRICE_EGP):
    global _gemini_key_index
    keys = _resolve_gemini_keys()
    if not keys:
        fallback = {
            'isInstaPayReceipt': True,
            'isSuccessScreen': True,
            'isTamperedOrSuspicious': False,
            'tamperSignals': [],
            'amountEgp': 0,
            'feesEgp': None,
            'totalAmountEgp': None,
            'receiverMatched': False,
            'receiverText': '',
            'senderInfo': '',
            'referenceNumber': '',
            'transferDateRaw': '',
            'transferDateIso': None,
            'confidence': 0,
            'reason': 'GEMINI_API_KEY غير متاح — تم تحويل الإيصال للمراجعة اليدوية.',
        }
        return fallback, evaluate_instapay_extraction(fallback, expected_amount_egp=expected_amount_egp)

    prompt = f"""You are a forensic financial receipt OCR and authenticity inspector for Egyptian InstaPay and Vodafone Cash (Ana Vodafone / VF Cash wallet) transfer screenshots (Arabic and English UI).

NOTE ON CROPPED MOBILE / IPHONE SCREENSHOTS:
The bottom section containing Reference Number ("المرجع" / "رقم العملية"), Date ("التاريخ"), Fees ("الرسوم"), or Total Amount ("إجمالي المبلغ") is often cropped off on mobile screens.
Do NOT treat cropped/missing bottom fields as suspicious if the visible top header ("تمت العملية بنجاح" / "تم التحويل بنجاح" / "Approved Transaction" + checkmark), the EGP amount, and the receiver box ("إلى" / "إلى انستاباي" / "To" / target wallet) are clearly genuine and unedited.

FORENSIC ANTI-FORGERY CHECKS (CRITICAL — check carefully before approving):
1. ARITHMETIC CONSISTENCY (when BOTH Fees and Total Amount are visible):
   - Extract numeric Transfer Amount ("amountEgp"), Fees ("feesEgp"), and Total Amount ("totalAmountEgp").
   - In genuine InstaPay receipts, Total Amount MUST equal Transfer Amount + Fees (for example: {expected_amount_egp} + 0.5 = {expected_amount_egp + 0.5} EGP, or {expected_amount_egp} + 0 = {expected_amount_egp} EGP).
   - If Fees > 0 (e.g. 0.5 EGP) and Total Amount equals Transfer Amount (e.g. Fees 0.5 EGP + Total Amount {expected_amount_egp} EGP instead of {expected_amount_egp + 0.5} EGP), or any mismatch > 0.15 EGP, set "isTamperedOrSuspicious": true and report it in "tamperSignals".
2. PIXEL & TYPOGRAPHY FORENSICS (Inspect digits around Transfer Amount, Total Amount, and Receiver):
   - Look closely for white or off-white rectangular paint-over patches, eraser smears, blur/pixelation halos, or uneven background shading next to/around digits (common when editing a previous amount with phone Markup/Paint).
   - Compare font family, stroke thickness, pure #000 black tone vs native dark UI charcoal, baseline alignment against "EGP", and sharpness relative to adjacent labels ("Fees", "Send Money").
   - Any pasted/drawn/overwritten digit or receiver address MUST set "isTamperedOrSuspicious": true and describe the exact artifact in "tamperSignals".

Expected receiver account (accept either InstaPay OR Vodafone Cash; ONLY inspect the RECEIVER / "إلى" / "To" / target wallet box, NEVER the sender box):
- InstaPay Phone: "{INSTAPAY_PHONE}" (or "+2{INSTAPAY_PHONE}")
- InstaPay IPA address: "{INSTAPAY_IPA}"
- Vodafone Cash wallet number: "{VFCASH_NUMBER}" (or "+2{VFCASH_NUMBER}")
- Masked/full receiver name: "{INSTAPAY_MASKED_PREFIX}**** ..." or "Abdelrahman Hamdi" / "عبدالرحمن ..." / "عبد الرحمن ..."
Minimum required amount: {expected_amount_egp} EGP.
Do NOT treat a {expected_amount_egp} EGP transfer as insufficient when {expected_amount_egp} EGP is the required amount for this student.

Extract ONLY valid JSON with these exact keys:
{{
  "isInstaPayReceipt": boolean,          // true if genuine Egyptian InstaPay / IPN OR Vodafone Cash ("فودافون كاش" / Ana Vodafone / VF Cash SMS/app confirmation) transfer receipt UI
  "isSuccessScreen": boolean,            // true ONLY if completed ("تمت العملية بنجاح" / "تم التحويل بنجاح" / "Approved Transaction" / "Transaction Successful" + checkmark), false if confirmation prompt or failed
  "isTamperedOrSuspicious": boolean,     // true if mismatched fonts, white paint-over smears, pasted numbers, blurred/edited fields, arithmetic mismatch (amount + fees != total), or fake screenshot
  "tamperSignals": string[],             // concrete visual or arithmetic editing anomalies observed, else []
  "amountEgp": number,                   // numeric Transfer Amount in EGP (e.g. 80, 100, 600); 0 if unreadable
  "feesEgp": number | null,              // numeric Fees in EGP if visible (e.g. 0, 0.5, 1), else null
  "totalAmountEgp": number | null,       // numeric Total Amount in EGP if visible (e.g. 80.5, 80), else null
  "receiverMatched": boolean,            // true if receiver box shows "{INSTAPAY_PHONE}" OR "{VFCASH_NUMBER}" OR "{INSTAPAY_IPA}" OR "{INSTAPAY_MASKED_PREFIX}..." OR "Abdelrahman Hamdi"
  "receiverText": string,                // exact visible lines from the "إلى / To / المحفظة المحول إليها" receiver section only
  "senderInfo": string,                  // visible sender IPA / phone / name from the "من / From" section (or empty string if cropped)
  "referenceNumber": string,             // digits ONLY of "المرجع" / "Reference Number" / "رقم العملية" if visible, else ""
  "transferDateRaw": string,             // visible date & time text if shown, else ""
  "transferDateIso": string | null,      // ISO-8601 date string YYYY-MM-DDTHH:mm:ss if visible, else null
  "confidence": number,                  // integer 0..100 confidence in legibility and authenticity
  "reason": string                       // short clear explanation in Arabic (1 sentence)
}}"""

    models = ['gemini-3-flash-preview', 'gemini-3.1-flash-lite-preview', 'gemini-3.5-flash-lite']
    parsed = None
    last_error = ''

    start_offset = _gemini_key_index % len(keys)
    _gemini_key_index = (_gemini_key_index + 1) % len(keys)

    payload_bytes = json.dumps({
        'contents': [{
            'parts': [
                {'text': prompt},
                {'inlineData': {'mimeType': mime_type or 'image/jpeg', 'data': image_base64}},
            ]
        }],
        'generationConfig': {
            'responseMimeType': 'application/json',
            'temperature': 0,
            'maxOutputTokens': 1024,
        },
    }).encode('utf-8')

    for ki in range(len(keys)):
        if parsed is not None:
            break
        api_key = keys[(start_offset + ki) % len(keys)]
        for model in models:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
            req = urllib.request.Request(
                url,
                data=payload_bytes,
                headers={'Content-Type': 'application/json'},
                method='POST',
            )
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    body = json.loads(resp.read().decode('utf-8', errors='replace'))
                raw_text = (
                    (body.get('candidates') or [{}])[0]
                    .get('content', {})
                    .get('parts', [{}])[0]
                    .get('text', '')
                )
                obj = json.loads(raw_text)
                parsed = {
                    'isInstaPayReceipt': bool(obj.get('isInstaPayReceipt')),
                    'isSuccessScreen': bool(obj.get('isSuccessScreen')),
                    'isTamperedOrSuspicious': bool(obj.get('isTamperedOrSuspicious')),
                    'tamperSignals': [str(s).strip() for s in (obj.get('tamperSignals') or []) if str(s or '').strip()],
                    'amountEgp': float(obj.get('amountEgp') or 0),
                    'feesEgp': float(obj['feesEgp']) if obj.get('feesEgp') is not None else None,
                    'totalAmountEgp': float(obj['totalAmountEgp']) if obj.get('totalAmountEgp') is not None else None,
                    'receiverMatched': bool(obj.get('receiverMatched')),
                    'receiverText': str(obj.get('receiverText') or ''),
                    'senderInfo': str(obj.get('senderInfo') or ''),
                    'referenceNumber': str(obj.get('referenceNumber') or ''),
                    'transferDateRaw': str(obj.get('transferDateRaw') or ''),
                    'transferDateIso': str(obj['transferDateIso']) if obj.get('transferDateIso') else None,
                    'confidence': float(obj.get('confidence') or 0),
                    'reason': str(obj.get('reason') or ''),
                }
                break
            except urllib.error.HTTPError as he:
                last_error = f"HTTP {he.code} ({model})"
                if he.code == 429:
                    break  # rotate immediately to next API key
                continue
            except Exception as err:
                last_error = f"{model}: {str(err)[:80]}"
                continue

    if parsed is None:
        fallback = {
            'isInstaPayReceipt': True,
            'isSuccessScreen': True,
            'isTamperedOrSuspicious': False,
            'tamperSignals': [],
            'amountEgp': 0,
            'feesEgp': None,
            'totalAmountEgp': None,
            'receiverMatched': False,
            'receiverText': '',
            'senderInfo': '',
            'referenceNumber': '',
            'transferDateRaw': '',
            'transferDateIso': None,
            'confidence': 40,
            'reason': f'تعذر الفحص التلقائي حالياً ({last_error[:60]}) — حُوّل الإيصال للمراجعة السريعة.',
        }
        return fallback, evaluate_instapay_extraction(fallback, expected_amount_egp=expected_amount_egp)

    return parsed, evaluate_instapay_extraction(parsed, expected_amount_egp=expected_amount_egp)

@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))
# ---------------------------------------------------------
# 4. TEMPLATES (CLINIQ RANKING DESIGN SYSTEM — ANTI-AI-SLOP)
# ---------------------------------------------------------

cliniq_fonts = """<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Cairo:wght@400;600;700&family=Inter:wght@400;500;600;700&family=Plus+Jakarta+Sans:wght@600;700;800&display=swap" rel="stylesheet">"""

cliniq_tokens_css = """/* hallmark: v2.0.0 | theme: cliniq-light (by request) | scope: app | surface: CliniQ Ranking */
/* critique: clean CliniQ blue-on-paper academic portal; zero emojis, zero purple gradients, preserved data tables and charts */
:root {
    --primary-50: #f2f7fd;
    --primary-100: #e6eff9;
    --primary-200: #c7dcf2;
    --primary-500: #2c71b5;
    --primary-600: #2161a8;
    --primary-700: #1c4e88;
    --primary-800: #1c4373;
    --bg: #f6f8fb;
    --surface: #ffffff;
    --surface-muted: #f0f4f8;
    --ink: #1d2530;
    --muted-ink: #617085;
    --border: #d8e1ec;
    --danger: #c42020;
    --danger-bg: #fef2f2;
    --danger-border: #fecaca;
    --success: #0e7c5b;
    --success-bg: #ecfdf5;
    --success-border: #a7f3d0;
    --warning: #b45309;
    --warning-bg: #fffbeb;
    --warning-border: #fde68a;
    --instapay: #5b2d90;
    --vfcash: #e60000;
    --amber-mark: #f59e0b;
    --amber-mark-on-dark: #fcd34d;
    --on-primary: #ffffff;
    --font-display: 'Plus Jakarta Sans', 'Cairo', system-ui, -apple-system, sans-serif;
    --font-body: 'Inter', 'Cairo', system-ui, -apple-system, sans-serif;
    --font-mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}

*, *::before, *::after { box-sizing: border-box; }
html, body { overflow-x: clip; margin: 0; padding: 0; }
body {
    font-family: var(--font-body);
    background-color: var(--bg);
    color: var(--ink);
    -webkit-font-smoothing: antialiased;
}
:focus-visible {
    outline: 2px solid var(--primary-500);
    outline-offset: 2px;
}
@media (prefers-reduced-motion: reduce) {
    *, *::before, *::after {
        animation-duration: 0.01ms !important;
        transition-duration: 0.01ms !important;
    }
}

.cq-brand {
    display: inline-flex;
    align-items: center;
    gap: 10px;
    text-decoration: none;
    color: inherit;
}
.cq-mark {
    position: relative;
    display: inline-block;
    width: 34px;
    height: 34px;
    flex-shrink: 0;
}
.cq-mark > span {
    position: absolute;
    inset: 0;
    mask-size: contain;
    -webkit-mask-size: contain;
    mask-repeat: no-repeat;
    -webkit-mask-repeat: no-repeat;
    mask-position: center;
    -webkit-mask-position: center;
}
.cq-mark-deep {
    background-color: var(--primary-800);
    mask-image: url('/static/cliniq-mark-deep.png');
    -webkit-mask-image: url('/static/cliniq-mark-deep.png');
}
.cq-mark-primary {
    background-color: var(--primary-600);
    mask-image: url('/static/cliniq-mark-primary.png');
    -webkit-mask-image: url('/static/cliniq-mark-primary.png');
}
.cq-mark-accent {
    background-color: var(--amber-mark);
    mask-image: url('/static/cliniq-mark-accent.png');
    -webkit-mask-image: url('/static/cliniq-mark-accent.png');
}
.cq-brand.mono .cq-mark-deep { background-color: rgba(255,255,255,0.78); }
.cq-brand.mono .cq-mark-primary { background-color: var(--on-primary); }
.cq-brand.mono .cq-mark-accent { background-color: var(--amber-mark-on-dark); }
.cq-wordmark {
    font-family: var(--font-display);
    font-size: 19px;
    font-weight: 700;
    letter-spacing: -0.02em;
    line-height: 1.1;
    color: var(--ink);
}
.cq-wordmark .q-accent { color: var(--primary-600); font-weight: 800; }
.cq-brand.mono .cq-wordmark { color: var(--on-primary); }
.cq-brand.mono .cq-wordmark .q-accent { color: var(--on-primary); }
.cq-wordmark-sub {
    display: block;
    font-family: var(--font-body);
    font-size: 12px;
    font-weight: 500;
    color: var(--muted-ink);
    margin-top: 2px;
}
.cq-brand.mono .cq-wordmark-sub { color: rgba(255,255,255,0.78); }"""

cliniq_logo_dark = """<span class="cq-brand mono">
    <span class="cq-mark" role="img" aria-label="CliniQ Ranking">
        <span class="cq-mark-deep" aria-hidden="true"></span>
        <span class="cq-mark-primary" aria-hidden="true"></span>
        <span class="cq-mark-accent" aria-hidden="true"></span>
    </span>
    <span>
        <span class="cq-wordmark">Clini<span class="q-accent">Q</span> Ranking</span>
        <span class="cq-wordmark-sub">AFM 27 Academic Portal</span>
    </span>
</span>"""

cliniq_logo_light = """<span class="cq-brand">
    <span class="cq-mark" role="img" aria-label="CliniQ Ranking">
        <span class="cq-mark-deep" aria-hidden="true"></span>
        <span class="cq-mark-primary" aria-hidden="true"></span>
        <span class="cq-mark-accent" aria-hidden="true"></span>
    </span>
    <span>
        <span class="cq-wordmark">Clini<span class="q-accent">Q</span> Ranking</span>
        <span class="cq-wordmark-sub">AFM 27 Academic Portal</span>
    </span>
</span>"""

auth_style = f"""{cliniq_fonts}
<style>
{cliniq_tokens_css}

body {{
    min-height: 100dvh;
    direction: ltr;
    background-color: var(--bg);
    color: var(--ink);
}}

.auth-shell {{
    min-height: 100dvh;
    display: grid;
    grid-template-columns: minmax(0, 5fr) minmax(0, 7fr);
}}

.auth-aside {{
    position: relative;
    overflow: hidden;
    background: linear-gradient(155deg, var(--primary-700) 0%, var(--primary-800) 100%);
    color: var(--on-primary);
    padding: 44px 42px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
}}

.auth-aside::before {{
    content: "";
    position: absolute;
    inset: 0;
    background-image:
        linear-gradient(to right, rgba(255,255,255,0.05) 1px, transparent 1px),
        linear-gradient(to bottom, rgba(255,255,255,0.05) 1px, transparent 1px);
    background-size: 48px 48px;
    pointer-events: none;
}}

.auth-aside-inner {{
    position: relative;
    z-index: 1;
    max-width: 420px;
    margin: auto 0;
    padding: 32px 0;
}}

.auth-aside h2 {{
    font-family: var(--font-display);
    font-size: 30px;
    font-weight: 700;
    line-height: 1.2;
    letter-spacing: -0.025em;
    margin: 0 0 12px 0;
    color: var(--on-primary);
    overflow-wrap: break-word;
    min-width: 0;
}}

.auth-aside-lead {{
    font-size: 15px;
    line-height: 1.6;
    color: rgba(255,255,255,0.82);
    margin: 0 0 28px 0;
}}

.auth-features {{
    list-style: none;
    margin: 0;
    padding: 0;
    border-top: 1px solid rgba(255,255,255,0.16);
}}

.auth-features li {{
    display: flex;
    align-items: flex-start;
    gap: 14px;
    padding: 16px 0;
    border-bottom: 1px solid rgba(255,255,255,0.12);
}}

.auth-feature-icon {{
    width: 34px;
    height: 34px;
    border-radius: 9px;
    background-color: rgba(255,255,255,0.11);
    display: inline-flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
    margin-top: 2px;
    color: var(--on-primary);
}}

.auth-feature-title {{
    font-size: 14px;
    font-weight: 600;
    color: var(--on-primary);
    margin-bottom: 3px;
}}

.auth-feature-desc {{
    font-size: 13px;
    line-height: 1.5;
    color: rgba(255,255,255,0.74);
}}

.auth-aside-foot {{
    position: relative;
    z-index: 1;
    font-size: 12px;
    color: rgba(255,255,255,0.68);
}}

.auth-topbar {{
    display: none;
    background: linear-gradient(135deg, var(--primary-700) 0%, var(--primary-800) 100%);
    color: var(--on-primary);
    padding: 14px 20px;
    align-items: center;
    justify-content: space-between;
}}

.auth-stage {{
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    padding: 36px 24px;
    min-width: 0;
}}

.auth-card {{
    width: 100%;
    max-width: 420px;
    background-color: var(--surface);
    border: 1px solid var(--border);
    border-radius: 16px;
    padding: 32px 30px;
    box-shadow: 0 8px 30px rgba(28, 67, 115, 0.06);
}}

.mode-switch {{
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 4px;
    background-color: var(--surface-muted);
    padding: 4px;
    border-radius: 10px;
    margin-bottom: 24px;
}}

.mode-switch a {{
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 9px 12px;
    border-radius: 7px;
    font-size: 14px;
    font-weight: 500;
    color: var(--muted-ink);
    text-decoration: none;
    transition: background-color 0.16s ease, color 0.16s ease;
}}

.mode-switch a:hover {{
    color: var(--ink);
}}

.mode-switch a.active {{
    background-color: var(--primary-600);
    color: var(--on-primary);
    font-weight: 600;
}}

.auth-card h1 {{
    font-family: var(--font-display);
    font-size: 24px;
    font-weight: 700;
    letter-spacing: -0.02em;
    color: var(--ink);
    margin: 0 0 6px 0;
}}

.auth-subtitle {{
    font-size: 14px;
    color: var(--muted-ink);
    margin: 0 0 22px 0;
    line-height: 1.5;
}}

.field {{
    margin-bottom: 16px;
}}

.field label {{
    display: block;
    font-size: 13px;
    font-weight: 600;
    color: var(--ink);
    margin-bottom: 6px;
}}

.field-wrap {{
    position: relative;
}}

.field input {{
    width: 100%;
    height: 44px;
    padding: 0 14px;
    border: 1px solid var(--border);
    border-radius: 10px;
    background-color: var(--surface);
    color: var(--ink);
    font-family: var(--font-body);
    font-size: 15px;
    transition: border-color 0.15s ease, box-shadow 0.15s ease;
}}

.field input:focus {{
    border-color: var(--primary-600);
    box-shadow: 0 0 0 3px var(--primary-100);
    outline: none;
}}

.pw-toggle {{
    position: absolute;
    right: 8px;
    top: 50%;
    transform: translateY(-50%);
    background: transparent;
    border: none;
    color: var(--muted-ink);
    cursor: pointer;
    padding: 6px 8px;
    font-size: 12px;
    font-weight: 600;
    font-family: var(--font-body);
    border-radius: 6px;
    width: auto;
    margin: 0;
}}
.pw-toggle:hover {{
    color: var(--ink);
    background-color: var(--surface-muted);
}}

.primary-btn {{
    width: 100%;
    height: 44px;
    margin-top: 6px;
    border: none;
    border-radius: 10px;
    background-color: var(--primary-600);
    color: var(--on-primary);
    font-family: var(--font-body);
    font-size: 15px;
    font-weight: 600;
    cursor: pointer;
    transition: background-color 0.15s ease, opacity 0.15s ease;
}}

.primary-btn:hover {{ background-color: var(--primary-700); }}
.primary-btn:disabled {{ opacity: 0.55; cursor: not-allowed; }}

.flash {{
    padding: 11px 14px;
    border-radius: 10px;
    margin-bottom: 18px;
    font-size: 13px;
    font-weight: 500;
    line-height: 1.45;
    border: 1px solid transparent;
}}
.flash.error {{
    background-color: var(--danger-bg);
    color: var(--danger);
    border-color: var(--danger-border);
}}
.flash.success {{
    background-color: var(--success-bg);
    color: var(--success);
    border-color: var(--success-border);
}}

.auth-note {{
    margin-top: 16px;
    padding: 10px 12px;
    border-radius: 9px;
    background-color: var(--primary-50);
    border: 1px solid var(--primary-200);
    color: var(--primary-800);
    font-size: 13px;
    line-height: 1.45;
}}

.auth-foot {{
    margin-top: 20px;
    text-align: center;
    font-size: 14px;
    color: var(--muted-ink);
}}

.auth-foot a {{
    color: var(--primary-600);
    font-weight: 600;
    text-decoration: none;
}}
.auth-foot a:hover {{ text-decoration: underline; }}

.telegram-link {{
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 8px;
    width: 100%;
    padding: 11px 14px;
    border-radius: 10px;
    border: 1px solid var(--border);
    background-color: var(--surface);
    color: var(--primary-700);
    font-size: 14px;
    font-weight: 600;
    text-decoration: none;
    transition: background-color 0.15s ease, border-color 0.15s ease;
}}
.telegram-link:hover {{
    background-color: var(--primary-50);
    border-color: var(--primary-200);
}}

@media (max-width: 960px) {{
    .auth-shell {{
        grid-template-columns: 1fr;
    }}
    .auth-aside {{ display: none; }}
    .auth-topbar {{ display: flex; }}
    .auth-stage {{
        padding: 28px 16px 40px;
        justify-content: flex-start;
    }}
    .auth-card {{
        padding: 24px 20px;
    }}
}}
</style>
"""

_auth_aside_features = """<ul class="auth-features">
    <li>
        <span class="auth-feature-icon" aria-hidden="true">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 3v18h18"/><path d="M18 17V9"/><path d="M13 17V5"/><path d="M8 17v-3"/></svg>
        </span>
        <div>
            <div class="auth-feature-title">Four-year academic breakdown</div>
            <div class="auth-feature-desc">Full scores across years one through four, longitudinal steps, and collapsible term totals.</div>
        </div>
    </li>
    <li>
        <span class="auth-feature-icon" aria-hidden="true">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="m16 12-4-4-4 4"/><path d="M12 16V8"/></svg>
        </span>
        <div>
            <div class="auth-feature-title">Target and rank calculators</div>
            <div class="auth-feature-desc">Measure exact marks needed in fifth year or points separating you from any batch rank.</div>
        </div>
    </li>
    <li>
        <span class="auth-feature-icon" aria-hidden="true">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 19.5v-15A2.5 2.5 0 0 1 6.5 2H20v20H6.5a2.5 2.5 0 0 1 0-5H20"/></svg>
        </span>
        <div>
            <div class="auth-feature-title">Residency matching archive</div>
            <div class="auth-feature-desc">Filterable 2024–2026 placements, CSV export, and rank-based residency match predictor.</div>
        </div>
    </li>
</ul>"""

_pw_toggle_js = """<script>
function togglePw(id, btn) {
    const inp = document.getElementById(id);
    if (!inp) return;
    const isHidden = inp.type === 'password';
    inp.type = isHidden ? 'text' : 'password';
    btn.textContent = isHidden ? 'Hide' : 'Show';
}
</script>"""

login_html = f"""<!doctype html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Sign in - CliniQ Ranking</title>
    <link rel="icon" type="image/png" href="{{{{ url_for('static', filename='logoTB.png') }}}}">
    {auth_style}
</head>
<body>
<div class="auth-shell">
    <aside class="auth-aside">
        <div style="position:relative; z-index:1;">
            <a href="/login" style="text-decoration:none;">{cliniq_logo_dark}</a>
        </div>
        <div class="auth-aside-inner">
            <h2>Your cohort standing, clearly laid out.</h2>
            <p class="auth-aside-lead">Track verified grades, cumulative rank progress, fifth-year targets, and residency placement records in one workspace.</p>
            {_auth_aside_features}
        </div>
        <div class="auth-aside-foot">CliniQ Ranking - Designed and coded by Abdo Hamdy Aly</div>
    </aside>

    <header class="auth-topbar">
        <a href="/login" style="text-decoration:none;">{cliniq_logo_dark}</a>
    </header>

    <main class="auth-stage">
        <div class="auth-card">
            <nav class="mode-switch" aria-label="Authentication mode">
                <a href="/login" class="active" aria-current="page">Sign in</a>
                <a href="/register">Create account</a>
            </nav>

            <h1>Sign in</h1>
            <p class="auth-subtitle">Welcome back to CliniQ Ranking.</p>

            {{% with messages = get_flashed_messages(with_categories=true) %}}
              {{% if messages %}}
                {{% for cat, msg in messages %}}
                <div class="flash {{{{ 'success' if cat == 'success' else 'error' }}}}">{{{{ msg }}}}</div>
                {{% endfor %}}
              {{% endif %}}
            {{% endwith %}}

            <form method="POST" autocomplete="on">
                <div class="field">
                    <label for="student_id">Student ID</label>
                    <input id="student_id" type="text" name="student_id" placeholder="Enter your seat number" required autofocus>
                </div>
                <div class="field">
                    <label for="password">Password</label>
                    <div class="field-wrap">
                        <input id="password" type="password" name="password" placeholder="Enter your password" required style="padding-right:64px;">
                        <button type="button" class="pw-toggle" onclick="togglePw('password', this)">Show</button>
                    </div>
                </div>
                <button type="submit" class="primary-btn">Sign in</button>
            </form>
        </div>
        <p class="auth-foot">New student? <a href="/register">Create an account</a></p>
    </main>
</div>
{_pw_toggle_js}
</body>
</html>"""

register_html = f"""<!doctype html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Create account - CliniQ Ranking</title>
    <link rel="icon" type="image/png" href="{{{{ url_for('static', filename='logoTB.png') }}}}">
    {auth_style}
</head>
<body>
<div class="auth-shell">
    <aside class="auth-aside">
        <div style="position:relative; z-index:1;">
            <a href="/login" style="text-decoration:none;">{cliniq_logo_dark}</a>
        </div>
        <div class="auth-aside-inner">
            <h2>One account for the full cohort record.</h2>
            <p class="auth-aside-lead">Register with your official student seat number to unlock your transcript, charts, calculators, and residency history.</p>
            {_auth_aside_features}
        </div>
        <div class="auth-aside-foot">CliniQ Ranking - Designed and coded by Abdo Hamdy Aly</div>
    </aside>

    <header class="auth-topbar">
        <a href="/login" style="text-decoration:none;">{cliniq_logo_dark}</a>
    </header>

    <main class="auth-stage">
        <div class="auth-card">
            <nav class="mode-switch" aria-label="Authentication mode">
                <a href="/login">Sign in</a>
                <a href="/register" class="active" aria-current="page">Create account</a>
            </nav>

            <h1>Create account</h1>
            <p class="auth-subtitle">Use your official seat number to verify your record.</p>

            {{% with messages = get_flashed_messages(with_categories=true) %}}
              {{% if messages %}}
                {{% for cat, msg in messages %}}
                <div class="flash {{{{ 'success' if cat == 'success' else 'error' }}}}">{{{{ msg }}}}</div>
                {{% endfor %}}
              {{% endif %}}
            {{% endwith %}}

            <form method="POST">
                <div class="field">
                    <label for="student_id">Student ID (seat number)</label>
                    <input id="student_id" type="text" name="student_id" placeholder="e.g. 1024" required autofocus>
                </div>
                <div class="field">
                    <label for="password">Password</label>
                    <div class="field-wrap">
                        <input id="password" type="password" name="password" placeholder="Choose a password" required style="padding-right:64px;">
                        <button type="button" class="pw-toggle" onclick="togglePw('password', this)">Show</button>
                    </div>
                </div>
                <button type="submit" class="primary-btn">Create account</button>
            </form>

            <div class="auth-note">Please register using your real Student ID so your transcript matches accurately.</div>
        </div>
        <p class="auth-foot">Already registered? <a href="/login">Sign in</a></p>
    </main>
</div>
{_pw_toggle_js}
</body>
</html>"""

reset_password_html = f"""<!doctype html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Reset password - CliniQ Ranking</title>
    <link rel="icon" type="image/png" href="{{{{ url_for('static', filename='logoTB.png') }}}}">
    {auth_style}
</head>
<body>
<div class="auth-shell">
    <aside class="auth-aside">
        <div style="position:relative; z-index:1;">
            <a href="/login" style="text-decoration:none;">{cliniq_logo_dark}</a>
        </div>
        <div class="auth-aside-inner">
            <h2>Secure access back to your account.</h2>
            <p class="auth-aside-lead">Choose a new password below. Your academic history and activation status remain unchanged.</p>
            {_auth_aside_features}
        </div>
        <div class="auth-aside-foot">CliniQ Ranking - Designed and coded by Abdo Hamdy Aly</div>
    </aside>

    <header class="auth-topbar">
        <a href="/login" style="text-decoration:none;">{cliniq_logo_dark}</a>
    </header>

    <main class="auth-stage">
        <div class="auth-card">
            {{% if invalid_reason %}}
                <h1>Link unavailable</h1>
                <p class="auth-subtitle">{{{{ invalid_reason }}}}</p>
                <a href="/login" class="primary-btn" style="display:flex;align-items:center;justify-content:center;text-decoration:none;">Back to sign in</a>
            {{% else %}}
                <h1>Set new password</h1>
                <p class="auth-subtitle">Resetting password for Student ID <strong>{{{{ student_id }}}}</strong>.</p>

                {{% if error_msg %}}
                <div class="flash error">{{{{ error_msg }}}}</div>
                {{% endif %}}

                <form method="POST">
                    <div class="field">
                        <label for="new_password">New password</label>
                        <div class="field-wrap">
                            <input id="new_password" type="password" name="password" minlength="4" placeholder="At least 4 characters" required autofocus style="padding-right:64px;">
                            <button type="button" class="pw-toggle" onclick="togglePw('new_password', this)">Show</button>
                        </div>
                    </div>
                    <div class="field">
                        <label for="confirm_password">Confirm new password</label>
                        <div class="field-wrap">
                            <input id="confirm_password" type="password" name="confirm_password" minlength="4" placeholder="Re-enter your password" required style="padding-right:64px;">
                            <button type="button" class="pw-toggle" onclick="togglePw('confirm_password', this)">Show</button>
                        </div>
                    </div>
                    <button type="submit" class="primary-btn">Save password and sign in</button>
                </form>
            {{% endif %}}
        </div>
        <p class="auth-foot"><a href="/login">Return to sign in</a></p>
    </main>
</div>
{_pw_toggle_js}
</body>
</html>"""

payment_html = f"""<!doctype html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Activate Account - CliniQ Ranking</title>
    <link rel="icon" type="image/png" href="{{{{ url_for('static', filename='logoTB.png') }}}}">
    {cliniq_fonts}
    <style>
    {cliniq_tokens_css}
    body {{
        min-height: 100dvh;
        background-color: var(--bg);
        color: var(--ink);
        padding: 28px 16px 48px;
        direction: ltr;
    }}
    .pay-wrap {{
        max-width: 480px;
        margin: 0 auto;
    }}
    .pay-header {{
        display: flex;
        align-items: center;
        justify-content: space-between;
        margin-bottom: 20px;
    }}
    .pay-logout {{
        font-size: 13px;
        font-weight: 600;
        color: var(--danger);
        text-decoration: none;
        padding: 7px 12px;
        border-radius: 8px;
        border: 1px solid var(--border);
        background-color: var(--surface);
        transition: background-color 0.15s ease;
    }}
    .pay-logout:hover {{ background-color: var(--danger-bg); }}
    .pay-surface {{
        background-color: var(--surface);
        border: 1px solid var(--border);
        border-radius: 16px;
        padding: 26px 24px;
        box-shadow: 0 8px 30px rgba(28, 67, 115, 0.06);
    }}
    .pay-title {{
        font-family: var(--font-display);
        font-size: 22px;
        font-weight: 700;
        letter-spacing: -0.02em;
        margin: 0 0 6px;
        color: var(--ink);
    }}
    .pay-desc {{
        font-size: 14px;
        color: var(--muted-ink);
        line-height: 1.55;
        margin: 0 0 18px;
    }}
    .price-banner {{
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 12px;
        padding: 12px 14px;
        border-radius: 12px;
        background-color: var(--primary-50);
        border: 1px solid var(--primary-200);
        margin-bottom: 20px;
        font-size: 14px;
        color: var(--primary-800);
    }}
    .price-meta {{
        display: flex;
        flex-direction: column;
        gap: 2px;
    }}
    .price-label {{
        font-weight: 600;
        color: var(--primary-800);
    }}
    .price-offer {{
        font-size: 12px;
        font-weight: 600;
        color: var(--primary-700);
    }}
    .price-values {{
        display: flex;
        align-items: baseline;
        gap: 8px;
        flex-shrink: 0;
    }}
    .price-old {{
        font-size: 14px;
        font-weight: 500;
        color: var(--muted-ink);
        text-decoration: line-through;
    }}
    .price-banner strong {{
        font-family: var(--font-display);
        font-size: 19px;
        color: var(--primary-700);
    }}
    .step-section {{
        padding: 18px 0;
        border-top: 1px solid var(--border);
    }}
    .step-label {{
        font-size: 14px;
        font-weight: 600;
        color: var(--ink);
        margin-bottom: 12px;
        display: flex;
        align-items: center;
        gap: 8px;
    }}
    .step-index {{
        width: 22px;
        height: 22px;
        border-radius: 50%;
        background-color: var(--primary-600);
        color: var(--on-primary);
        display: inline-flex;
        align-items: center;
        justify-content: center;
        font-size: 12px;
        font-weight: 700;
    }}
    .method-tabs {{
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: 4px;
        background-color: var(--surface-muted);
        padding: 4px;
        border-radius: 10px;
        margin-bottom: 14px;
    }}
    .method-tab {{
        border: none;
        background: transparent;
        padding: 9px 10px;
        border-radius: 7px;
        font-family: var(--font-body);
        font-size: 13px;
        font-weight: 600;
        color: var(--muted-ink);
        cursor: pointer;
        transition: background-color 0.15s ease, color 0.15s ease;
    }}
    .method-tab.active-insta {{ background-color: var(--surface); color: var(--instapay); box-shadow: 0 1px 4px rgba(0,0,0,0.08); }}
    .method-tab.active-vf {{ background-color: var(--surface); color: var(--vfcash); box-shadow: 0 1px 4px rgba(0,0,0,0.08); }}
    .method-body {{
        text-align: center;
        padding: 6px 0 2px;
    }}
    .method-sub {{
        font-size: 13px;
        color: var(--muted-ink);
        margin: 8px 0 12px;
    }}
    .pay-action-btn {{
        display: inline-flex;
        align-items: center;
        justify-content: center;
        width: 100%;
        height: 44px;
        border-radius: 10px;
        color: var(--on-primary);
        font-size: 14px;
        font-weight: 600;
        text-decoration: none;
        transition: opacity 0.15s ease;
    }}
    .pay-action-btn:hover {{ opacity: 0.92; }}
    .pay-action-btn.insta {{ background-color: var(--instapay); }}
    .pay-action-btn.vf {{ background-color: var(--vfcash); }}
    .copy-row {{
        margin-top: 10px;
        background-color: var(--surface-muted);
        border: 1px solid var(--border);
        border-radius: 9px;
        padding: 8px 10px;
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 8px;
        text-align: left;
    }}
    .copy-val {{
        font-family: var(--font-mono);
        font-size: 12px;
        color: var(--ink);
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
        min-width: 0;
        flex: 1;
    }}
    .copy-val.big {{ font-size: 15px; font-weight: 700; }}
    .copy-caption {{
        display: block;
        font-size: 12px;
        font-weight: 600;
        color: var(--muted-ink);
    }}
    .copy-btn {{
        border: 1px solid var(--border);
        background-color: var(--surface);
        color: var(--ink);
        border-radius: 7px;
        padding: 5px 11px;
        font-family: var(--font-body);
        font-size: 12px;
        font-weight: 600;
        cursor: pointer;
        flex-shrink: 0;
        transition: background-color 0.15s ease;
    }}
    .copy-btn:hover {{ background-color: var(--primary-50); }}
    .dropzone {{
        border: 1.5px dashed var(--border);
        border-radius: 12px;
        padding: 20px 14px;
        text-align: center;
        background-color: var(--bg);
        cursor: pointer;
        transition: border-color 0.15s ease, background-color 0.15s ease;
    }}
    .dropzone:hover, .dropzone.has-file {{
        border-color: var(--primary-600);
        background-color: var(--primary-50);
    }}
    .preview-wrap {{
        display: flex;
        align-items: center;
        gap: 12px;
        text-align: left;
    }}
    .preview-img {{
        width: 56px;
        height: 76px;
        border-radius: 8px;
        object-fit: cover;
        border: 1px solid var(--border);
        flex-shrink: 0;
    }}
    .verify-btn {{
        margin-top: 12px;
        width: 100%;
        height: 44px;
        border: none;
        border-radius: 10px;
        background-color: var(--primary-600);
        color: var(--on-primary);
        font-family: var(--font-body);
        font-size: 14px;
        font-weight: 600;
        cursor: pointer;
        transition: background-color 0.15s ease, opacity 0.15s ease;
    }}
    .verify-btn:hover {{ background-color: var(--primary-700); }}
    .verify-btn:disabled {{ opacity: 0.55; cursor: not-allowed; }}
    .result-banner {{
        margin-top: 12px;
        padding: 12px 14px;
        border-radius: 10px;
        font-size: 13px;
        line-height: 1.5;
        display: none;
    }}
    .result-banner.approved {{ display: block; background-color: var(--success-bg); color: var(--success); border: 1px solid var(--success-border); }}
    .result-banner.pending_review, .result-banner.flagged {{ display: block; background-color: var(--warning-bg); color: var(--warning); border: 1px solid var(--warning-border); }}
    .result-banner.rejected {{ display: block; background-color: var(--danger-bg); color: var(--danger); border: 1px solid var(--danger-border); }}
    .prior-notice {{
        margin-bottom: 16px;
        padding: 11px 13px;
        border-radius: 10px;
        background-color: var(--warning-bg);
        border: 1px solid var(--warning-border);
        color: var(--warning);
        font-size: 13px;
        line-height: 1.5;
    }}
    .support-foot {{
        margin-top: 16px;
        text-align: center;
        font-size: 13px;
        color: var(--muted-ink);
    }}
    .support-foot a {{
        color: var(--primary-600);
        font-weight: 600;
        text-decoration: none;
    }}
    .support-foot a:hover {{ text-decoration: underline; }}
    </style>
</head>
<body>
<div class="pay-wrap">
    <header class="pay-header">
        <a href="/payment" style="text-decoration:none;">{cliniq_logo_light}</a>
        <a href="/logout" class="pay-logout">Sign out</a>
    </header>

    <main class="pay-surface">
        <h1 class="pay-title">Unlock CliniQ Ranking</h1>
        <p class="pay-desc">Send a one-time transfer via InstaPay or Vodafone Cash and upload the screenshot for automatic AI activation.</p>

        <div class="price-banner">
            <div class="price-meta">
                <span class="price-label">One-time cohort access</span>
                <span class="price-offer">Limited-time offer</span>
            </div>
            <div class="price-values">
                <del class="price-old">{{{{ original_price_egp }}}} EGP</del>
                <strong>{{{{ price_egp }}}} EGP</strong>
            </div>
        </div>

        {{% if latest_submission and latest_submission.status in ['pending_review', 'flagged'] %}}
        <div class="prior-notice">
            You have a previous receipt queued for review{{% if latest_submission.reference_number %}} (Ref: <strong>{{{{ latest_submission.reference_number }}}}</strong>){{% endif %}}. Access unlocks once approved.
        </div>
        {{% endif %}}

        <section class="step-section">
            <div class="step-label"><span class="step-index">1</span> Send {{{{ price_egp }}}} EGP</div>
            <div class="method-tabs" role="tablist">
                <button type="button" id="tabInsta" class="method-tab active-insta" onclick="switchMethod('instapay')">InstaPay</button>
                <button type="button" id="tabVf" class="method-tab" onclick="switchMethod('vfcash')">Vodafone Cash</button>
            </div>

            <div id="panelInsta" class="method-body">
                <svg viewBox="0 0 184 36" style="height:24px;width:auto;" aria-label="InstaPay">
                    <text x="0" y="27" font-family="Inter, Arial, sans-serif" font-size="24" font-weight="800" font-style="italic" letter-spacing="-0.5" fill="#5B2D90">INSTA</text>
                    <path d="M84 8 L94 18 L84 28 L89 28 L99 18 L89 8 Z" fill="#F47B20" />
                    <path d="M93 8 L103 18 L93 28 L98 28 L108 18 L98 8 Z" fill="#F47B20" opacity="0.82" />
                    <text x="109" y="27" font-family="Inter, Arial, sans-serif" font-size="24" font-weight="800" font-style="italic" letter-spacing="-0.5" fill="#5B2D90">PAY</text>
                </svg>
                <div class="method-sub">Opens directly in the InstaPay app with the recipient filled in.</div>
                <a href="{{{{ instapay_link }}}}" target="_blank" rel="noopener noreferrer" class="pay-action-btn insta">Pay {{{{ price_egp }}}} EGP with InstaPay</a>
                <div class="copy-row">
                    <span class="copy-val">{{{{ instapay_link }}}}</span>
                    <button type="button" class="copy-btn" onclick="copyText('{{{{ instapay_link }}}}', this)">Copy</button>
                </div>
            </div>

            <div id="panelVf" class="method-body" style="display:none;">
                <div style="display:inline-flex;align-items:center;gap:8px;">
                    <svg viewBox="0 0 36 36" style="height:26px;width:26px;" aria-label="Vodafone Cash">
                        <circle cx="18" cy="18" r="18" fill="#E60000" />
                        <path d="M21.2 7.5c-5.8 0-10.2 4.4-10.2 10.1 0 5.6 4.1 9.9 9.5 9.9 4.7 0 8.2-3.4 8.2-7.8 0-3.9-2.8-6.6-6.7-6.6-1.5 0-2.8.4-3.7 1.1.4-2.5 2-4.3 4.4-4.9.6-.2 1-.7 1-1.3 0-.8-.7-1.5-1.5-1.5h-1z" fill="#FFFFFF" />
                        <circle cx="20.7" cy="19.9" r="3.4" fill="#E60000" />
                    </svg>
                    <span style="font-size:18px;font-weight:800;color:#e60000;">vodafone Cash</span>
                </div>
                <div class="method-sub">Pay through the link or transfer to the wallet number below.</div>
                <a href="{{{{ vfcash_link }}}}" target="_blank" rel="noopener noreferrer" class="pay-action-btn vf">Pay {{{{ price_egp }}}} EGP with Vodafone Cash</a>
                <div class="copy-row">
                    <div style="min-width:0;flex:1;">
                        <span class="copy-caption">Wallet number</span>
                        <span class="copy-val big">{{{{ vfcash_number }}}}</span>
                    </div>
                    <button type="button" class="copy-btn" onclick="copyText('{{{{ vfcash_number }}}}', this)">Copy</button>
                </div>
                <div class="copy-row">
                    <span class="copy-val">{{{{ vfcash_link }}}}</span>
                    <button type="button" class="copy-btn" onclick="copyText('{{{{ vfcash_link }}}}', this)">Copy</button>
                </div>
            </div>
        </section>

        <section class="step-section" style="padding-bottom:0;">
            <div class="step-label"><span class="step-index">2</span> Upload transfer screenshot</div>
            <input type="file" id="receiptInput" accept="image/png,image/jpeg,image/jpg,image/webp" style="display:none;">
            <div id="dropzone" class="dropzone" role="button" tabindex="0" onclick="document.getElementById('receiptInput').click()" onkeydown="if(event.key==='Enter'||event.key===' ')document.getElementById('receiptInput').click()">
                <div id="dropPlaceholder">
                    <div style="font-size:14px;font-weight:600;color:var(--ink);">Choose InstaPay or Vodafone Cash screenshot</div>
                    <div style="font-size:13px;color:var(--muted-ink);margin-top:4px;">Cropped mobile screenshots are supported.</div>
                </div>
                <div id="dropPreview" class="preview-wrap" style="display:none;">
                    <img id="previewImg" class="preview-img" alt="Receipt preview">
                    <div style="min-width:0;flex:1;">
                        <div id="previewName" style="font-size:13px;font-weight:600;color:var(--ink);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;"></div>
                        <div style="font-size:12px;color:var(--primary-600);margin-top:4px;">Select to change screenshot</div>
                    </div>
                </div>
            </div>

            <button type="button" id="verifyBtn" class="verify-btn" disabled onclick="submitReceipt()">Verify and unlock instantly</button>
            <div id="resultBanner" class="result-banner" role="status"></div>
        </section>
    </main>

    <div class="support-foot">
        Need help? <a href="https://t.me/Abdo_Hamdi6" target="_blank" rel="noopener noreferrer">Contact admin on Telegram</a>
    </div>
</div>

<script>
let compressedDataUrl = null;
let isCompressing = false;
let isSubmitting = false;

function switchMethod(method) {{
    const isInsta = method === 'instapay';
    document.getElementById('panelInsta').style.display = isInsta ? 'block' : 'none';
    document.getElementById('panelVf').style.display = isInsta ? 'none' : 'block';
    document.getElementById('tabInsta').className = 'method-tab' + (isInsta ? ' active-insta' : '');
    document.getElementById('tabVf').className = 'method-tab' + (!isInsta ? ' active-vf' : '');
}}

function copyText(text, btn) {{
    navigator.clipboard.writeText(text).then(() => {{
        const orig = btn.textContent;
        btn.textContent = 'Copied';
        setTimeout(() => btn.textContent = orig, 1800);
    }}).catch(() => {{
        window.prompt('Copy value:', text);
    }});
}}

async function compressReceiptFile(file) {{
    const objectUrl = URL.createObjectURL(file);
    try {{
        const img = await new Promise((resolve, reject) => {{
            const el = new Image();
            el.onload = () => resolve(el);
            el.onerror = () => reject(new Error('Could not read the selected image file.'));
            el.src = objectUrl;
        }});
        const maxDim = 1280;
        const scale = Math.min(1, maxDim / Math.max(img.width, img.height, 1));
        const width = Math.max(1, Math.round(img.width * scale));
        const height = Math.max(1, Math.round(img.height * scale));
        const canvas = document.createElement('canvas');
        canvas.width = width;
        canvas.height = height;
        const ctx = canvas.getContext('2d');
        ctx.fillStyle = '#ffffff';
        ctx.fillRect(0, 0, width, height);
        ctx.drawImage(img, 0, 0, width, height);
        let quality = 0.82;
        let dataUrl = canvas.toDataURL('image/jpeg', quality);
        while (dataUrl.length > 480000 && quality > 0.45) {{
            quality -= 0.1;
            dataUrl = canvas.toDataURL('image/jpeg', quality);
        }}
        return dataUrl;
    }} finally {{
        URL.revokeObjectURL(objectUrl);
    }}
}}

function escapeHtml(s) {{
    return String(s || '').replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
}}

function showBanner(status, message, ref) {{
    const banner = document.getElementById('resultBanner');
    banner.className = 'result-banner ' + status;
    let html = escapeHtml(message);
    if (ref) {{
        html += '<div style="margin-top:4px;font-family:var(--font-mono);font-size:12px;">Ref: ' + escapeHtml(ref) + '</div>';
    }}
    banner.innerHTML = html;
}}

document.getElementById('receiptInput').addEventListener('change', async function(e) {{
    const file = e.target.files && e.target.files[0];
    if (!file) return;
    isCompressing = true;
    document.getElementById('verifyBtn').disabled = true;
    document.getElementById('resultBanner').className = 'result-banner';
    try {{
        compressedDataUrl = await compressReceiptFile(file);
        document.getElementById('previewImg').src = compressedDataUrl;
        document.getElementById('previewName').textContent = file.name;
        document.getElementById('dropPlaceholder').style.display = 'none';
        document.getElementById('dropPreview').style.display = 'flex';
        document.getElementById('dropzone').classList.add('has-file');
        document.getElementById('verifyBtn').disabled = false;
    }} catch (err) {{
        compressedDataUrl = null;
        showBanner('rejected', err.message || 'Could not read image.');
    }} finally {{
        isCompressing = false;
    }}
}});

async function submitReceipt() {{
    if (!compressedDataUrl || isCompressing || isSubmitting) return;
    isSubmitting = true;
    const btn = document.getElementById('verifyBtn');
    btn.disabled = true;
    btn.textContent = 'Verifying receipt...';
    try {{
        const res = await fetch('/payment/verify', {{
            method: 'POST',
            headers: {{ 'Content-Type': 'application/json' }},
            body: JSON.stringify({{ imageDataUrl: compressedDataUrl }}),
        }});
        const data = await res.json().catch(() => ({{}}));
        if (!res.ok) {{
            showBanner('rejected', data.message || 'Verification failed. Please try again.');
            btn.disabled = false;
            btn.textContent = 'Verify and unlock instantly';
            return;
        }}
        showBanner(data.status || 'pending_review', data.message || '', data.referenceNumber);
        if (data.status === 'approved' || data.unlocked) {{
            btn.textContent = 'Account activated, redirecting...';
            setTimeout(() => {{ window.location.href = '/'; }}, 1000);
        }} else {{
            btn.disabled = false;
            btn.textContent = 'Upload another receipt';
        }}
    }} catch (err) {{
        showBanner('rejected', 'Network error. Please try again.');
        btn.disabled = false;
        btn.textContent = 'Verify and unlock instantly';
    }} finally {{
        isSubmitting = false;
    }}
}}
</script>
</body>
</html>"""

admin_html = f"""<!doctype html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Admin Panel - CliniQ Ranking</title>
    <link rel="icon" type="image/png" href="{{{{ url_for('static', filename='logoTB.png') }}}}">
    {cliniq_fonts}
    <style>
    {cliniq_tokens_css}
    body {{
        background-color: var(--bg);
        color: var(--ink);
        padding: 24px 16px 48px;
    }}
    .admin-wrap {{
        max-width: 1200px;
        margin: 0 auto;
    }}
    .admin-header {{
        display: flex;
        align-items: center;
        justify-content: space-between;
        flex-wrap: wrap;
        gap: 12px;
        background-color: var(--surface);
        border: 1px solid var(--border);
        border-radius: 14px;
        padding: 16px 22px;
        margin-bottom: 20px;
    }}
    .header-actions {{ display: flex; gap: 8px; flex-wrap: wrap; }}
    .btn {{
        display: inline-flex;
        align-items: center;
        justify-content: center;
        padding: 9px 15px;
        border-radius: 9px;
        border: 1px solid transparent;
        font-family: var(--font-body);
        font-size: 13px;
        font-weight: 600;
        text-decoration: none;
        cursor: pointer;
        transition: background-color 0.15s ease, border-color 0.15s ease;
    }}
    .btn-primary {{ background-color: var(--primary-600); color: var(--on-primary); }}
    .btn-primary:hover {{ background-color: var(--primary-700); }}
    .btn-outline {{ background-color: var(--surface); color: var(--ink); border-color: var(--border); }}
    .btn-outline:hover {{ background-color: var(--surface-muted); }}
    .btn-success {{ background-color: var(--success); color: var(--on-primary); }}
    .btn-danger {{ background-color: var(--danger); color: var(--on-primary); }}
    .btn-warn {{ background-color: var(--warning); color: var(--on-primary); }}
    .flash {{
        padding: 12px 16px;
        border-radius: 10px;
        margin-bottom: 16px;
        font-size: 14px;
        font-weight: 500;
        border: 1px solid transparent;
    }}
    .flash.success {{ background-color: var(--success-bg); color: var(--success); border-color: var(--success-border); }}
    .flash.error {{ background-color: var(--danger-bg); color: var(--danger); border-color: var(--danger-border); }}
    .reset-link-box {{
        background-color: var(--primary-50);
        border: 1px solid var(--primary-200);
        border-radius: 12px;
        padding: 16px 18px;
        margin-bottom: 20px;
    }}
    .reset-link-row {{
        display: flex;
        gap: 8px;
        align-items: center;
        flex-wrap: wrap;
        margin-top: 10px;
    }}
    .reset-link-input {{
        flex: 1;
        min-width: 240px;
        height: 40px;
        padding: 0 12px;
        border-radius: 8px;
        border: 1px solid var(--primary-200);
        background-color: var(--surface);
        font-family: var(--font-mono);
        font-size: 13px;
        color: var(--ink);
    }}
    .admin-grid {{
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
        gap: 16px;
        margin-bottom: 24px;
    }}
    .panel {{
        background-color: var(--surface);
        border: 1px solid var(--border);
        border-radius: 14px;
        padding: 20px;
    }}
    .panel h3 {{
        font-family: var(--font-display);
        font-size: 16px;
        font-weight: 700;
        margin: 0 0 6px;
        color: var(--ink);
    }}
    .panel p {{
        font-size: 13px;
        color: var(--muted-ink);
        margin: 0 0 14px;
        line-height: 1.5;
    }}
    .panel-form {{
        display: flex;
        gap: 8px;
        flex-wrap: wrap;
    }}
    .panel-input {{
        flex: 1;
        min-width: 140px;
        height: 38px;
        padding: 0 12px;
        border: 1px solid var(--border);
        border-radius: 8px;
        font-family: var(--font-body);
        font-size: 14px;
        color: var(--ink);
    }}
    .panel-input:focus {{
        border-color: var(--primary-600);
        outline: none;
    }}
    .table-wrap {{
        overflow-x: auto;
        margin-top: 12px;
    }}
    table {{
        width: 100%;
        border-collapse: collapse;
        font-size: 14px;
    }}
    th, td {{
        padding: 11px 10px;
        border-bottom: 1px solid var(--border);
        text-align: center;
        vertical-align: middle;
    }}
    th {{
        background-color: var(--surface-muted);
        color: var(--ink);
        font-weight: 600;
        font-size: 13px;
    }}
    .badge {{
        padding: 4px 10px;
        border-radius: 999px;
        font-size: 12px;
        font-weight: 600;
        display: inline-block;
    }}
    .badge-approved {{ background-color: var(--success-bg); color: var(--success); }}
    .badge-pending_review {{ background-color: var(--warning-bg); color: var(--warning); }}
    .badge-flagged {{ background-color: var(--danger-bg); color: var(--danger); }}
    .badge-rejected {{ background-color: var(--surface-muted); color: var(--muted-ink); }}
    .thumb {{
        width: 52px;
        height: 68px;
        object-fit: cover;
        border-radius: 6px;
        border: 1px solid var(--border);
        cursor: pointer;
    }}
    .modal {{
        display: none;
        position: fixed;
        inset: 0;
        background-color: rgba(15, 23, 42, 0.8);
        z-index: 999;
        align-items: center;
        justify-content: center;
        padding: 20px;
    }}
    .modal img {{
        max-width: 92%;
        max-height: 90vh;
        border-radius: 10px;
        background-color: var(--surface);
    }}
    </style>
</head>
<body>
<div class="admin-wrap">
    <header class="admin-header">
        <a href="/" style="text-decoration:none;">{cliniq_logo_light}</a>
        <div class="header-actions">
            <a href="/" class="btn btn-outline">View site</a>
            <a href="/residency?year=2026" class="btn btn-outline">Residency</a>
            <a href="/logout" class="btn btn-danger">Sign out</a>
        </div>
    </header>

    {{% with messages = get_flashed_messages(with_categories=true) %}}
      {{% if messages %}}
        {{% for cat, msg in messages %}}
        <div class="flash {{{{ 'success' if cat == 'success' else 'error' }}}}">{{{{ msg }}}}</div>
        {{% endfor %}}
      {{% endif %}}
    {{% endwith %}}

    {{% if reset_link %}}
    <div class="reset-link-box">
        <div style="font-weight:700;font-size:15px;color:var(--primary-800);">Direct password reset link generated for Student ID {{{{ reset_link_student_id }}}}</div>
        <div style="font-size:13px;color:var(--muted-ink);margin-top:4px;">Valid once for 24 hours. Opening it lets the student set a new password and signs them in automatically.</div>
        <div class="reset-link-row">
            <input type="text" id="generatedResetUrl" class="reset-link-input" value="{{{{ reset_link }}}}" readonly>
            <button type="button" class="btn btn-primary" onclick="copyResetLink(this)">Copy link</button>
        </div>
    </div>
    {{% endif %}}

    <section class="admin-grid">
        <div class="panel">
            <h3>Direct password reset link</h3>
            <p>Enter a registered Student ID to generate a single-use link for them to choose a new password.</p>
            <form method="POST" action="/admin/generate-reset-link" class="panel-form">
                <input type="text" name="student_id" class="panel-input" placeholder="Student ID" required>
                <button type="submit" class="btn btn-primary">Generate link</button>
            </form>
        </div>

        <div class="panel">
            <h3>Pre-approve ID</h3>
            <p>Activate a registered student immediately or whitelist an ID before registration.</p>
            <form method="POST" action="/admin/preapprove" class="panel-form">
                <input type="text" name="student_id" class="panel-input" placeholder="Student ID" required>
                <button type="submit" class="btn btn-success">Activate / whitelist</button>
            </form>
        </div>

        <div class="panel">
            <h3>Telegram bot webhook</h3>
            <p>Register this deployment URL with Telegram so inline Approve and Reject buttons work.</p>
            <form method="POST" action="/admin/setup-telegram-webhook" class="panel-form">
                <button type="submit" class="btn btn-outline">Connect Telegram webhook</button>
            </form>
        </div>

        <div class="panel">
            <h3>Quick password reset (123456)</h3>
            <p>Fallback action to reset a student password directly to 123456.</p>
            <form method="POST" action="/admin/reset_password" class="panel-form">
                <input type="text" name="student_id" class="panel-input" placeholder="Student ID" required>
                <button type="submit" class="btn btn-warn">Reset to 123456</button>
            </form>
        </div>
    </section>

    <section class="panel" style="margin-bottom:20px;">
        <h3>AI receipt submissions</h3>
        <p>Flagged and pending receipts appear first for manual approval or rejection.</p>
        {{% if submissions %}}
        <div class="table-wrap">
            <table>
                <thead>
                    <tr>
                        <th>Receipt</th>
                        <th>Student ID</th>
                        <th>Status</th>
                        <th>Amount</th>
                        <th>Reference</th>
                        <th>Confidence</th>
                        <th>AI reason</th>
                        <th>Action</th>
                    </tr>
                </thead>
                <tbody>
                    {{% for sub in submissions %}}
                    <tr>
                        <td><img src="{{{{ sub.image_data_url }}}}" class="thumb" onclick="openImg(this.src)" alt="receipt"></td>
                        <td><strong>{{{{ sub.user.student_id }}}}</strong></td>
                        <td><span class="badge badge-{{{{ sub.status }}}}">{{{{ sub.status }}}}</span></td>
                        <td>{{{{ sub.amount_egp|round(2) }}}} / {{{{ sub.expected_amount_egp|round(0)|int }}}}</td>
                        <td style="font-family:var(--font-mono);font-size:12px;">{{{{ sub.reference_number or '' }}}}</td>
                        <td>{{{{ sub.ai_confidence }}}}%</td>
                        <td style="max-width:260px;text-align:right;direction:rtl;font-size:12px;">{{{{ sub.ai_reason or '' }}}}</td>
                        <td>
                            {{% if sub.status != 'approved' %}}
                            <a href="/admin/submission/{{{{ sub.id }}}}/approve" class="btn btn-success" style="margin:2px;">Approve</a>
                            {{% endif %}}
                            {{% if sub.status != 'rejected' %}}
                            <a href="/admin/submission/{{{{ sub.id }}}}/reject" class="btn btn-danger" style="margin:2px;">Reject</a>
                            {{% endif %}}
                        </td>
                    </tr>
                    {{% endfor %}}
                </tbody>
            </table>
        </div>
        {{% else %}}
            <p style="margin-bottom:0;">No AI receipt submissions yet.</p>
        {{% endif %}}
    </section>

    <section class="panel">
        <h3>Legacy pending requests</h3>
        {{% if requests %}}
        <div class="table-wrap">
            <table>
                <thead><tr><th>Student ID</th><th>Status</th><th>Action</th></tr></thead>
                <tbody>
                    {{% for req in requests %}}
                    <tr>
                        <td>{{{{ req.user.student_id }}}}</td>
                        <td>{{{{ req.status }}}}</td>
                        <td><a href="/approve/{{{{ req.id }}}}" class="btn btn-success">Approve</a></td>
                    </tr>
                    {{% endfor %}}
                </tbody>
            </table>
        </div>
        {{% else %}}
            <p style="margin-bottom:0;">No pending legacy requests.</p>
        {{% endif %}}
    </section>
</div>
<div id="imgModal" class="modal" onclick="this.style.display='none'"><img id="modalImg" src="" alt="Full receipt"></div>
<script>
function openImg(src) {{
    document.getElementById('modalImg').src = src;
    document.getElementById('imgModal').style.display = 'flex';
}}
function copyResetLink(btn) {{
    const inp = document.getElementById('generatedResetUrl');
    if (!inp) return;
    navigator.clipboard.writeText(inp.value).then(() => {{
        const orig = btn.textContent;
        btn.textContent = 'Copied';
        setTimeout(() => btn.textContent = orig, 1800);
    }}).catch(() => {{
        inp.select();
        document.execCommand('copy');
    }});
}}
</script>
</body>
</html>"""
# ---------------------------------------------------------
# 5. MAIN TEMPLATE (ORIGINAL STYLE & CHARTS RESTORED)
# ---------------------------------------------------------
html_template = f"""<!doctype html>
<html lang="ar" dir="rtl">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>CliniQ Ranking - AFM 27</title>
    <link rel="icon" type="image/png" href="{{{{ url_for('static', filename='logoTB.png') }}}}">
    {cliniq_fonts}
    <style>
        {cliniq_tokens_css}
        body {{
            background-color: var(--bg);
            color: var(--ink);
            text-align: center;
            padding: 24px 16px 48px;
        }}
        .container {{
            margin: 0 auto;
            max-width: 1120px;
            width: 100%;
            background-color: var(--surface);
            border: 1px solid var(--border);
            padding: 24px 28px 32px;
            border-radius: 16px;
            box-shadow: 0 8px 30px rgba(28, 67, 115, 0.05);
        }}
        .header {{
            display: flex;
            align-items: center;
            justify-content: space-between;
            flex-wrap: wrap;
            gap: 16px;
            padding-bottom: 20px;
            border-bottom: 1px solid var(--border);
            margin-bottom: 22px;
            direction: ltr;
        }}
        .header-content {{ display: flex; align-items: center; gap: 16px; }}
        .header-meta {{
            text-align: left;
            font-size: 13px;
            color: var(--muted-ink);
        }}
        .header-meta a {{
            color: var(--primary-600);
            text-decoration: none;
            font-weight: 600;
        }}
        .header-meta a:hover {{ text-decoration: underline; }}
        .header-right {{
            display: flex;
            align-items: center;
            gap: 10px;
            flex-wrap: wrap;
        }}
        .id-pill {{
            font-family: var(--font-mono);
            font-size: 13px;
            font-weight: 600;
            color: var(--primary-800);
            background-color: var(--primary-50);
            border: 1px solid var(--primary-200);
            padding: 7px 12px;
            border-radius: 8px;
        }}
        .logout-btn {{
            background-color: var(--surface);
            color: var(--danger);
            border: 1px solid var(--danger-border);
            padding: 8px 15px;
            border-radius: 8px;
            text-decoration: none;
            font-weight: 600;
            font-size: 13px;
            transition: background-color 0.15s ease;
        }}
        .logout-btn:hover {{ background-color: var(--danger-bg); }}

        .nav-buttons {{
            display: flex;
            justify-content: center;
            gap: 10px;
            margin: 0 0 26px;
            flex-wrap: wrap;
            direction: ltr;
        }}
        .nav-btn {{
            padding: 10px 18px;
            font-size: 14px;
            font-weight: 600;
            border: 1px solid var(--border);
            border-radius: 9px;
            cursor: pointer;
            transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
            text-decoration: none;
            color: var(--ink);
            background-color: var(--surface);
        }}
        .nav-btn:hover {{
            background-color: var(--primary-50);
            border-color: var(--primary-200);
            color: var(--primary-700);
        }}
        .nav-btn.active {{
            background-color: var(--primary-600);
            border-color: var(--primary-600);
            color: var(--on-primary);
        }}
        .nav-btn.admin {{
            background-color: var(--ink);
            border-color: var(--ink);
            color: var(--on-primary);
        }}
        .nav-btn.admin:hover {{
            background-color: var(--primary-800);
            border-color: var(--primary-800);
            color: var(--on-primary);
        }}

        /* Preserved grades table styles */
        table {{
            border-collapse: collapse;
            margin: auto;
            width: 100%;
            font-size: 18px;
            direction: rtl;
            background-color: #fff;
            font-family: Arial, sans-serif;
        }}
        th, td {{
            border: 1px solid #ccc;
            padding: 10px;
            text-align: center;
        }}
        th {{ width: 40%; }}
        td {{ width: 60%; font-weight: bold; }}
        .title {{
            font-weight: bold;
            font-size: 20px;
            background-color: #b3e5fc;
            color: #000;
        }}
        .footer {{ background-color: #a0d080; font-style: italic; }}
        .first-year {{ background-color: #e0f7fa; }}
        .second-year {{ background-color: #fff3e0; }}
        .third-year {{ background-color: #ede7f6; }}
        .fourth-year {{ background-color: #d0e0ff; }}
        .totals {{ background-color: #d0f8ce; }}
        .rank {{ background-color: #ffe0f0; }}

        form.calc-form {{
            margin: 12px auto 24px;
            max-width: 440px;
            display: flex;
            flex-direction: column;
            align-items: center;
            gap: 14px;
            direction: ltr;
            background-color: var(--bg);
            border: 1px solid var(--border);
            border-radius: 14px;
            padding: 24px 22px;
        }}
        .calc-heading {{
            font-family: var(--font-display);
            font-size: 22px;
            font-weight: 700;
            color: var(--ink);
            margin: 0;
        }}
        .dual-input {{ display: flex; gap: 16px; align-items: center; flex-wrap: wrap; justify-content: center; direction: ltr; width: 100%; }}
        .dual-input label {{ font-size: 13px; font-weight: 600; color: var(--muted-ink); margin-bottom: 6px; display: block; text-align: left; }}
        .dual-input input {{
            font-size: 16px;
            padding: 0 14px;
            height: 44px;
            width: 220px;
            border: 1px solid var(--border);
            border-radius: 10px;
            background-color: var(--surface);
            color: var(--ink);
            font-family: var(--font-body);
            transition: border-color 0.15s ease, box-shadow 0.15s ease;
        }}
        .dual-input input:focus {{
            border-color: var(--primary-600);
            box-shadow: 0 0 0 3px var(--primary-100);
            outline: none;
        }}
        input[type="submit"] {{
            font-size: 15px;
            font-weight: 600;
            padding: 11px 24px;
            border-radius: 10px;
            background-color: var(--primary-600);
            color: var(--on-primary);
            border: none;
            cursor: pointer;
            font-family: var(--font-body);
            transition: background-color 0.15s ease;
        }}
        input[type="submit"]:hover {{ background-color: var(--primary-700); }}

        .distance-result {{
            background-color: var(--primary-700);
            color: var(--on-primary);
            padding: 28px 24px;
            border-radius: 16px;
            margin: 24px 0;
            direction: ltr;
        }}
        .distance-result h2 {{
            font-family: var(--font-display);
            font-size: 22px;
            font-weight: 700;
            margin: 0 0 8px;
            color: var(--on-primary);
        }}
        .distance-result h3 {{
            font-size: 20px;
            margin: 0 0 22px;
            color: var(--amber-mark-on-dark);
            font-weight: 600;
        }}

        .progress-arrow-container {{ display: flex; align-items: center; justify-content: center; margin: 28px 0; position: relative; direction: ltr; flex-wrap: wrap; gap: 16px; }}
        .progress-circle {{ width: 132px; height: 132px; border-radius: 50%; display: flex; flex-direction: column; align-items: center; justify-content: center; color: var(--on-primary); font-weight: 700; border: 2px solid rgba(255,255,255,0.28); }}
        .current-circle {{ background-color: var(--primary-800); }}
        .target-circle {{ background-color: var(--success); }}
        .circle-label {{ font-size: 13px; margin-bottom: 4px; opacity: 0.9; font-weight: 500; }}
        .circle-value {{ font-size: 24px; font-weight: 800; font-family: var(--font-display); }}
        .progress-arrow {{ flex: 0 0 180px; height: 6px; background-color: rgba(255,255,255,0.35); margin: 0 12px; border-radius: 4px; position: relative; }}
        .progress-difference {{ position: absolute; top: -42px; left: 50%; transform: translateX(-50%); background-color: var(--surface); color: var(--ink); padding: 6px 14px; border-radius: 999px; font-size: 13px; font-weight: 700; white-space: nowrap; }}
        .progress-difference.positive {{ background-color: var(--success); color: var(--on-primary); }}
        .progress-difference.negative {{ background-color: var(--danger); color: var(--on-primary); }}
        .progress-difference.neutral {{ background-color: var(--primary-500); color: var(--on-primary); }}

        .motivational-message {{
            background-color: rgba(255,255,255,0.12);
            border: 1px solid rgba(255,255,255,0.2);
            color: var(--on-primary);
            padding: 18px 20px;
            border-radius: 12px;
            margin: 14px 0 0;
            font-size: 17px;
            font-weight: 500;
            line-height: 1.55;
        }}
        .motivational-message .highlight-number {{ font-size: 22px; font-weight: 800; text-decoration: underline; }}

        .chart-title {{
            font-family: var(--font-display);
            font-size: 19px;
            font-weight: 700;
            color: var(--ink);
            margin: 30px 0 14px 0;
            padding: 12px 16px;
            background-color: var(--primary-50);
            border: 1px solid var(--primary-200);
            border-radius: 10px;
            direction: ltr;
        }}
        .chart-img {{
            max-width: 100%;
            height: auto;
        }}
        .percentile-box {{
            background-color: var(--primary-700);
            color: var(--on-primary);
            font-family: var(--font-display);
            font-size: 18px;
            font-weight: 700;
            padding: 14px 20px;
            margin: 18px auto;
            border-radius: 10px;
            max-width: 440px;
            direction: ltr;
        }}
        .missing-msg {{
            font-size: 16px;
            font-weight: 600;
            color: var(--danger);
            background-color: var(--danger-bg);
            border: 1px solid var(--danger-border);
            padding: 14px 18px;
            border-radius: 10px;
            direction: ltr;
        }}
        @media (max-width: 720px) {{
            .container {{ padding: 18px 14px; }}
            table {{ font-size: 14px; }}
        }}
    </style>
    <script>
      window.va = window.va || function () {{ (window.vaq = window.vaq || []).push(arguments); }};
      function toggleTerm2() {{
          const rows = document.querySelectorAll('.term2-row');
          const arrow = document.getElementById('term2Arrow');
          let willHide = false;
          rows.forEach(r => {{
              if (r.style.display === 'none') {{
                  r.style.display = '';
                  willHide = false;
              }} else {{
                  r.style.display = 'none';
                  willHide = true;
              }}
          }});
          if (arrow) {{
              arrow.textContent = willHide ? '▲' : '▼';
          }}
      }}
    </script>
    <script defer src="/_vercel/insights/script.js"></script>
</head>
<body>
    <div class="container">
        <header class="header">
            <div class="header-content">
                <a href="/" style="text-decoration:none;">{cliniq_logo_light}</a>
                <div class="header-meta">
                    By <a href="https://t.me/Abdo_Hamdi6" target="_blank" rel="noopener noreferrer">Abdo Hamdy Aly</a>
                </div>
            </div>
            <div class="header-right">
                <span class="id-pill">ID: {{{{ current_user.student_id }}}}</span>
                <a href="/logout" class="logout-btn">Sign out</a>
            </div>
        </header>

        <nav class="nav-buttons" aria-label="Primary navigation">
            <a href="/?mode=search" class="nav-btn {{{{ 'active' if mode == 'search' or not mode else '' }}}}">My Result</a>
            <a href="/?mode=distance" class="nav-btn {{{{ 'active' if mode == 'distance' else '' }}}}">How Far I Am</a>
            <a href="/?mode=need" class="nav-btn {{{{ 'active' if mode == 'need' else '' }}}}">How Much I Need</a>
            <a href="/residency?year=2026" class="nav-btn">Residency Matching</a>
            <a href="/residency/predict" class="nav-btn">Residency Predictor</a>
            {{% if current_user.is_admin %}}
                <a href="/admin" class="nav-btn admin">Admin Panel</a>
            {{% endif %}}
        </nav>

        {{% if mode == 'need' %}}
        <form class="calc-form" method="POST" action="/?mode=need">
            <h2 class="calc-heading">How much I need</h2>
            <div class="dual-input">
                <div>
                    <label for="target_pct">Target total percentage (%)</label>
                    <input id="target_pct" type="number" name="target_percentage" step="0.01" min="0" max="100" placeholder="e.g. 90" required>
                </div>
            </div>
            <input type="submit" value="Calculate required">
        </form>

        {{% if need_result %}}
        <div class="distance-result">
            <h2>Required Analysis (Remaining 1 Year - 5th Year)</h2>
            <h3>{{{{ need_result['student_name'] }}}}</h3>

            <div class="progress-arrow-container">
                <div class="progress-circle current-circle">
                    <div class="circle-label">Current (4 Yrs)</div>
                    <div class="circle-value">{{{{ need_result['current_percentage'] }}}}%</div>
                </div>

                <div class="progress-arrow">
                    <div class="progress-difference {{% if need_result['required_coming_percentage'] > 0 and need_result['required_coming_percentage'] <= 100 %}}positive{{% elif need_result['required_coming_percentage'] > 100 %}}negative{{% else %}}neutral{{% endif %}}">
                        {{% if need_result['required_coming_percentage'] > 100 %}}
                            Above 100%
                        {{% elif need_result['required_coming_percentage'] < 0 %}}
                            Target Achieved
                        {{% else %}}
                            Need {{{{ need_result['required_coming_percentage'] }}}}%
                        {{% endif %}}
                    </div>
                </div>

                <div class="progress-circle target-circle">
                    <div class="circle-label">Target Total</div>
                    <div class="circle-value">{{{{ need_result['target_percentage'] }}}}%</div>
                </div>
            </div>

            <div class="motivational-message">
                To reach <span class="highlight-number">{{{{ need_result['target_percentage'] }}}}%</span> Total,<br>
                you need to score <span class="highlight-number">{{{{ need_result['required_coming_score'] }}}}</span> marks
                out of 1245 in the 5th Year.<br>
                (Approx <span class="highlight-number">{{{{ need_result['required_coming_percentage'] }}}}%</span> of the remaining total)
            </div>

            {{% if need_result['required_coming_percentage'] > 100 %}}
                <div class="motivational-message" style="background-color: var(--danger); border-color: transparent;">
                    This target is currently out of reach (requires more than 100% of remaining marks). Consider setting a lower target.
                </div>
            {{% elif need_result['required_coming_percentage'] < 0 %}}
                <div class="motivational-message" style="background-color: var(--success); border-color: transparent;">
                    Congratulations. You have already exceeded your target percentage.
                </div>
            {{% elif need_result['required_coming_percentage'] <= 50 %}}
                <div class="motivational-message" style="background-color: var(--success); border-color: transparent;">
                    Very achievable target. You need <span class="highlight-number">{{{{ need_result['required_coming_percentage'] }}}}%</span> of the remaining marks.
                </div>
            {{% elif need_result['required_coming_percentage'] <= 75 %}}
                <div class="motivational-message" style="background-color: var(--warning); border-color: transparent;">
                    Challenging but doable. You need <span class="highlight-number">{{{{ need_result['required_coming_percentage'] }}}}%</span> of the remaining marks.
                </div>
            {{% else %}}
                <div class="motivational-message" style="background-color: var(--primary-800); border-color: rgba(255,255,255,0.28);">
                    Tough target. You need <span class="highlight-number">{{{{ need_result['required_coming_percentage'] }}}}%</span> of the remaining marks. Stay focused and give it everything.
                </div>
            {{% endif %}}
        </div>
        {{% endif %}}

        {{% elif mode == 'distance' %}}
        <form class="calc-form" method="POST" action="/?mode=distance">
            <h2 class="calc-heading">How far I am</h2>
            <div class="dual-input">
                <div>
                    <label for="target_rank">Target rank</label>
                    <input id="target_rank" type="number" name="target_rank" min="1" placeholder="e.g. 50" required>
                </div>
            </div>
            <input type="submit" value="Calculate distance">
        </form>

        {{% if distance_result %}}
        <div class="distance-result">
            <h2>Distance Analysis</h2>
            <h3>{{{{ distance_result['student_name'] }}}}</h3>

            <div class="progress-arrow-container">
                <div class="progress-circle current-circle">
                    <div class="circle-label">Current</div>
                    <div class="circle-value">#{{{{ distance_result['current_rank'] }}}}</div>
                </div>

                <div class="progress-arrow">
                    <div class="progress-difference {{% if distance_result['points_needed'] > 0 %}}positive{{% elif distance_result['points_needed'] == 0 %}}neutral{{% else %}}negative{{% endif %}}">
                        {{% if distance_result['points_needed'] > 0 %}}
                            {{{{ distance_result['points_needed'] }}}} Marks Behind
                        {{% elif distance_result['points_needed'] == 0 %}}
                            At Target
                        {{% else %}}
                            {{{{ distance_result['points_needed']|abs }}}} Marks Ahead
                        {{% endif %}}
                    </div>
                </div>

                <div class="progress-circle target-circle">
                    <div class="circle-label">Target</div>
                    <div class="circle-value">#{{{{ distance_result['target_rank'] }}}}</div>
                </div>
            </div>

            {{% if distance_result['points_needed'] > 0 %}}
                <div class="motivational-message">
                    The difference between your current rank (#{{{{ distance_result['current_rank'] }}}}) and rank #{{{{ distance_result['target_rank'] }}}} is <span class="highlight-number">{{{{ distance_result['points_needed'] }}}}</span> marks.
                </div>
            {{% elif distance_result['points_needed'] == 0 %}}
                <div class="motivational-message" style="background-color: var(--success); border-color: transparent;">
                    You are exactly at rank #{{{{ distance_result['target_rank'] }}}}.
                </div>
            {{% else %}}
                <div class="motivational-message" style="background-color: var(--success); border-color: transparent;">
                    You are ahead of your target by <span class="highlight-number">{{{{ distance_result['points_needed']|abs }}}}</span> marks.
                </div>
            {{% endif %}}
        </div>
        {{% endif %}}

        {{% else %}}
        {{% if result %}}
        <table>
            <tr><td colspan="2" class="title">Student: {{{{ result['NAME'] }}}}</td></tr>
            <tr><th class="title">MARK</th><th class="title">SUBJECT</th></tr>
            {{% for key, value in result.items() %}}
                {{% if key != 'ID' and key != 'NAME' %}}
                    {{% set key_upper = key.upper().strip() %}}
                    {{% if key_upper in ['FIRST YEAR', 'LONG FIRST YEAR', 'RESEARCH STEP I', 'COMMUNICATION STEP I', 'PROFESSIONALISM STEP I'] %}}
                        {{% set css_class = 'first-year' %}}
                    {{% elif key_upper in ['SECOND YEAR', 'LONG SECOND YEAR', 'RESEARCH STEP II', 'COMMUNICATION STEP II', 'PROFESSIONALISM STEP II'] %}}
                        {{% set css_class = 'second-year' %}}
                    {{% elif key_upper in ['THIRD YEAR', 'LONG THIRD YEAR', 'RESEARCH STEP III', 'COMMUNICATION STEP III', 'PROFESSIONALISM STEP III'] %}}
                        {{% set css_class = 'third-year' %}}
                    {{% elif key_upper in ['FOURTH YEAR', 'FOURTH YEAR TERM 2', 'LONG FOURTH YEAR', 'RESEARCH STEP IV', 'COMMUNICATION STEP IV', 'PROFESSIONALISM STEP IV', 'RESEARCH STEP IIII', 'COMMUNICATION STEP IIII', 'PROFESSIONALISM STEP IIII'] %}}
                        {{% set css_class = 'fourth-year' %}}
                    {{% elif key_upper in ['TOTAL', 'TOTAL RANK', '%', 'PERCENTAGE'] %}}
                        {{% set css_class = 'totals' %}}
                    {{% elif 'RANK' in key_upper %}}
                        {{% set css_class = 'rank' %}}
                    {{% else %}}
                        {{% set css_class = '' %}}
                    {{% endif %}}
                    {{% if key_upper == 'FOURTH YEAR' %}}
                        <tr class="{{{{ css_class }}}}" style="cursor: pointer; user-select: none;" onclick="toggleTerm2()" title="Click to collapse/expand Term 2">
                            <td>
                                {{{{ value }}}}
                                <span id="term2Arrow" style="margin-right: 8px; font-size: 13px; font-weight: bold; color: #333;">▼</span>
                            </td>
                            <td>
                                {{{{ key }}}}
                                <span style="font-size: 11px; color: #555; font-weight: normal; margin-right: 5px;">(Click to collapse/expand Term 2)</span>
                            </td>
                        </tr>
                    {{% elif key_upper in ['FOURTH YEAR TERM 2', 'FOURTH YEAR TERM 2 RANK'] %}}
                        <tr class="{{{{ css_class }}}} term2-row" style="background-color: #eaf1fb;">
                            <td style="padding-right: 20px;">{{{{ value }}}}</td>
                            <td style="padding-right: 20px;">&#8627; {{{{ key }}}}</td>
                        </tr>
                    {{% else %}}
                        <tr class="{{{{ css_class }}}}"><td>{{{{ value }}}}</td><td>{{{{ key }}}}</td></tr>
                    {{% endif %}}
                {{% endif %}}
            {{% endfor %}}
            <tr class="footer"><td colspan="2">Designed and Coded by Abdo Hamdy Aly</td></tr>
            <tr>
                <td colspan="2" style="text-align: center; font-size: 16px; padding: 14px;">
                    <a href="https://t.me/Abdo_Hamdi6" target="_blank" rel="noopener noreferrer" style="text-decoration: none; color: #1d2530;">
                        Telegram: @Abdo_Hamdi6
                    </a>
                </td>
            </tr>
        </table>

        {{% if plot_url %}}
            <div class="chart-title">Student Score Distribution</div>
            <img class="chart-img" src="data:image/png;base64,{{{{ plot_url }}}}" alt="Student score distribution chart">
            {{% if percentile %}}
                <div class="percentile-box">
                    You are in the {{{{ percentile }}}}th percentile
                </div>
            {{% endif %}}
        {{% endif %}}

        {{% if rank_progress_url %}}
            <div class="chart-title">Cumulative Rank Progress</div>
            <img class="chart-img" src="data:image/png;base64,{{{{ rank_progress_url }}}}" alt="Cumulative rank progress chart">
        {{% endif %}}

        {{% else %}}
            <p class="missing-msg">Student data not found. Please contact admin.</p>
        {{% endif %}}
        {{% endif %}}
    </div>
</body>
</html>"""

residency_template = f"""<!doctype html>
<html lang="ar" dir="rtl">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Residency Matching - CliniQ Ranking</title>
    <link rel="icon" type="image/png" href="{{{{ url_for('static', filename='logoTB.png') }}}}">
    {cliniq_fonts}
    <style>
        {cliniq_tokens_css}
        body {{ background-color: var(--bg); color: var(--ink); text-align: center; padding: 24px 16px 48px; }}
        .container {{ margin: 0 auto; width: 100%; max-width: 1400px; background-color: var(--surface); border: 1px solid var(--border); padding: 24px 28px; border-radius: 16px; box-shadow: 0 8px 30px rgba(28, 67, 115, 0.05); }}
        .res-header {{ display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px; padding-bottom: 18px; border-bottom: 1px solid var(--border); margin-bottom: 20px; direction: ltr; }}
        .res-title {{ font-family: var(--font-display); font-size: 24px; font-weight: 700; color: var(--ink); margin: 0 0 18px; direction: ltr; }}
        .nav-buttons {{ display: flex; justify-content: center; gap: 10px; margin: 18px 0 24px; flex-wrap: wrap; direction: ltr; }}
        .nav-btn {{ padding: 10px 18px; font-size: 14px; font-weight: 600; border: 1px solid var(--border); border-radius: 9px; cursor: pointer; text-decoration: none; color: var(--ink); background-color: var(--surface); transition: background-color 0.15s ease, border-color 0.15s ease; }}
        .nav-btn:hover {{ background-color: var(--primary-50); border-color: var(--primary-200); color: var(--primary-700); }}
        .nav-btn.active {{ background-color: var(--primary-600); border-color: var(--primary-600); color: var(--on-primary); }}
        .nav-btn.export {{ background-color: var(--success); border-color: var(--success); color: var(--on-primary); }}
        .nav-btn.export:hover {{ opacity: 0.92; background-color: var(--success); color: var(--on-primary); }}

        .stats-container {{ display: flex; justify-content: center; gap: 14px; margin: 20px 0 16px; flex-wrap: wrap; direction: ltr; }}
        .stat-box {{ background-color: var(--primary-50); border: 1px solid var(--primary-200); color: var(--primary-800); padding: 14px 26px; border-radius: 12px; min-width: 130px; }}
        .stat-box.post {{ background-color: var(--success-bg); border-color: var(--success-border); color: var(--success); }}
        .stat-box.nopost {{ background-color: var(--warning-bg); border-color: var(--warning-border); color: var(--warning); }}
        .stat-box.waiting {{ background-color: var(--danger-bg); border-color: var(--danger-border); color: var(--danger); }}
        .stat-box.notselected {{ background-color: var(--surface-muted); border-color: var(--border); color: var(--muted-ink); }}
        .stat-number {{ font-family: var(--font-display); font-size: 28px; font-weight: 700; margin: 4px 0 0; }}
        .stat-label {{ font-size: 13px; font-weight: 600; }}

        .legend-container {{ display: flex; justify-content: center; gap: 22px; margin: 14px 0 20px; flex-wrap: wrap; font-size: 14px; font-weight: 500; color: var(--muted-ink); }}
        .legend-item {{ display: inline-flex; align-items: center; gap: 8px; }}
        .legend-dot {{ width: 15px; height: 15px; border-radius: 4px; display: inline-block; border: 1px solid rgba(0,0,0,0.15); }}

        .search-box {{ margin: 16px auto 20px; max-width: 420px; direction: ltr; }}
        .search-box input {{ font-family: var(--font-body); font-size: 15px; padding: 11px 18px; width: 100%; border: 1px solid var(--border); border-radius: 10px; background-color: var(--surface); color: var(--ink); transition: border-color 0.15s ease, box-shadow 0.15s ease; }}
        .search-box input:focus {{ border-color: var(--primary-600); box-shadow: 0 0 0 3px var(--primary-100); outline: none; }}

        /* Preserved residency table styles */
        .table-container {{ overflow-x: auto; margin: 16px 0; border-radius: 12px; border: 1px solid #e0e0e0; }}
        table {{ border-collapse: collapse; margin: 0 auto; width: 100%; font-size: 15px; direction: rtl; background-color: #fff; font-family: Arial, sans-serif; }}
        th {{ background-color: #1c4e88; color: white; padding: 14px 12px; font-weight: 700; border: 1px solid rgba(0,0,0,0.08); }}
        td {{ padding: 12px 10px; border: 1px solid #e0e0e0; }}
        .rank-col {{ font-weight: bold; width: 75px; text-align: center; }}
        .row-boast {{ background-color: #c8e6c9 !important; font-weight: 600; color: #1b5e20; }}
        .row-no-boast {{ background-color: #ffecb3 !important; color: #424242; }}
        .row-waiting, .row-not-taken {{ background-color: #ffcdd2 !important; color: #b71c1c; }}
        tbody tr:hover {{ filter: brightness(0.96); transition: filter 0.15s ease; }}
    </style>
    <script>
        function filterTable() {{
            const input = document.getElementById('searchInput');
            const filter = input.value.toUpperCase();
            const table = document.getElementById('residencyTable');
            const tr = table.getElementsByTagName('tr');
            for (let i = 1; i < tr.length; i++) {{
                let found = false;
                const td = tr[i].getElementsByTagName('td');
                for (let j = 0; j < td.length; j++) {{
                    if (td[j] && (td[j].textContent || td[j].innerText).toUpperCase().indexOf(filter) > -1) {{
                        found = true; break;
                    }}
                }}
                tr[i].style.display = found ? '' : 'none';
            }}
        }}
    </script>
</head>
<body>
    <div class="container">
        <header class="res-header">
            <a href="/" style="text-decoration:none;">{cliniq_logo_light}</a>
            <a href="/" class="nav-btn">Back to My Result</a>
        </header>

        <h1 class="res-title">Residency Matching {{{{ year }}}}</h1>
        <div class="nav-buttons">
            <a href="/residency?year=2024" class="nav-btn {{{{ 'active' if year == '2024' else '' }}}}">2024</a>
            <a href="/residency?year=2025" class="nav-btn {{{{ 'active' if year == '2025' else '' }}}}">2025</a>
            <a href="/residency?year=2026" class="nav-btn {{{{ 'active' if year == '2026' else '' }}}}">2026</a>
            <a href="/residency/predict" class="nav-btn">Residency Predictor</a>
            <a href="/residency/download?year={{{{ year }}}}" class="nav-btn export">Download CSV ({{{{ year }}}})</a>
        </div>

        {{% if df_empty %}}
            <p style="color:var(--danger); font-size:18px; font-weight:600;">No data available</p>
        {{% else %}}
            <div class="stats-container">
                <div class="stat-box"><div class="stat-label">Total</div><div class="stat-number">{{{{ results|length }}}}</div></div>
                <div class="stat-box post"><div class="stat-label">With Post</div><div class="stat-number">{{{{ boast_count }}}}</div></div>
                <div class="stat-box nopost"><div class="stat-label">Without Post</div><div class="stat-number">{{{{ no_boast_count }}}}</div></div>
                {{% if waiting_count > 0 %}}
                <div class="stat-box waiting"><div class="stat-label">Waiting</div><div class="stat-number">{{{{ waiting_count }}}}</div></div>
                {{% endif %}}
                {{% if not_taken_count > 0 %}}
                <div class="stat-box notselected"><div class="stat-label">Not Selected</div><div class="stat-number">{{{{ not_taken_count }}}}</div></div>
                {{% endif %}}
            </div>

            <div class="legend-container">
                <span class="legend-item"><span class="legend-dot" style="background-color: #c8e6c9;"></span> بوست (With Post)</span>
                <span class="legend-item"><span class="legend-dot" style="background-color: #ffecb3;"></span> بدون بوست (Without Post)</span>
                <span class="legend-item"><span class="legend-dot" style="background-color: #ffcdd2;"></span> ويتنج / لم يختر (Waiting / Not Selected)</span>
            </div>

            <div class="search-box"><input type="text" id="searchInput" onkeyup="filterTable()" placeholder="Search specialty, hospital, or rank..."></div>
            <div class="table-container">
                <table id="residencyTable">
                    <thead>
                        <tr>
                            {{% for col in columns %}}
                            <th>{{{{ col }}}}</th>
                            {{% endfor %}}
                        </tr>
                    </thead>
                    <tbody>
                        {{% for row in results %}}
                        <tr class="{{{{ row.get('_row_class', '') }}}}">
                            {{% for col in columns %}}
                            {{% set cell_val = row.get(col, '') %}}
                            {{% if cell_val in ['nan', 'NaN', 'None', '-'] %}}{{% set cell_val = '' %}}{{% endif %}}
                            <td class="{{{{ 'rank-col' if col == 'RANK' else '' }}}}">{{{{ cell_val }}}}</td>
                            {{% endfor %}}
                        </tr>
                        {{% endfor %}}
                    </tbody>
                </table>
            </div>
        {{% endif %}}
    </div>
</body>
</html>"""

predict_template = f"""<!doctype html>
<html lang="en" dir="ltr">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Residency Predictor - CliniQ Ranking</title>
    <link rel="icon" type="image/png" href="{{{{ url_for('static', filename='logoTB.png') }}}}">
    {cliniq_fonts}
    <style>
        {cliniq_tokens_css}
        body {{
            background-color: var(--bg);
            color: var(--ink);
            padding: 24px 16px 48px;
        }}
        .tabular {{ font-variant-numeric: tabular-nums; }}
        .container {{
            margin: 0 auto;
            max-width: 1180px;
            width: 100%;
            background-color: var(--surface);
            border: 1px solid var(--border);
            padding: 24px 28px 34px;
            border-radius: 16px;
            box-shadow: 0 8px 30px rgba(28, 67, 115, 0.05);
        }}
        .header {{
            display: flex;
            align-items: center;
            justify-content: space-between;
            flex-wrap: wrap;
            gap: 16px;
            padding-bottom: 20px;
            border-bottom: 1px solid var(--border);
            margin-bottom: 22px;
        }}
        .header-content {{ display: flex; align-items: center; gap: 16px; }}
        .header-meta {{ font-size: 13px; color: var(--muted-ink); }}
        .header-meta a {{ color: var(--primary-600); text-decoration: none; font-weight: 600; }}
        .header-meta a:hover {{ text-decoration: underline; }}
        .header-right {{ display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }}
        .id-pill {{
            font-family: var(--font-mono);
            font-size: 13px;
            font-weight: 600;
            color: var(--primary-800);
            background-color: var(--primary-50);
            border: 1px solid var(--primary-200);
            padding: 7px 12px;
            border-radius: 8px;
        }}
        .logout-btn {{
            background-color: var(--surface);
            color: var(--danger);
            border: 1px solid var(--danger-border);
            padding: 8px 15px;
            border-radius: 8px;
            text-decoration: none;
            font-weight: 600;
            font-size: 13px;
            transition: background-color 0.15s ease;
        }}
        .logout-btn:hover {{ background-color: var(--danger-bg); }}

        .nav-buttons {{
            display: flex;
            justify-content: center;
            gap: 10px;
            margin: 0 0 24px;
            flex-wrap: wrap;
        }}
        .nav-btn {{
            padding: 10px 18px;
            font-size: 14px;
            font-weight: 600;
            border: 1px solid var(--border);
            border-radius: 9px;
            cursor: pointer;
            transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
            text-decoration: none;
            color: var(--ink);
            background-color: var(--surface);
        }}
        .nav-btn:hover {{
            background-color: var(--primary-50);
            border-color: var(--primary-200);
            color: var(--primary-700);
        }}
        .nav-btn.active {{
            background-color: var(--primary-600);
            border-color: var(--primary-600);
            color: var(--on-primary);
        }}
        .nav-btn.admin {{
            background-color: var(--primary-50);
            border-color: var(--primary-200);
            color: var(--primary-700);
        }}

        /* Hero banner */
        .pred-hero {{
            position: relative;
            overflow: hidden;
            border-radius: 14px;
            background: linear-gradient(155deg, var(--primary-700) 0%, var(--primary-800) 100%);
            color: var(--on-primary);
            padding: 28px 30px;
            margin-bottom: 20px;
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 24px;
            flex-wrap: wrap;
        }}
        .pred-hero::before {{
            content: "";
            position: absolute;
            inset: 0;
            background-image:
                linear-gradient(to right, rgba(255,255,255,0.05) 1px, transparent 1px),
                linear-gradient(to bottom, rgba(255,255,255,0.05) 1px, transparent 1px);
            background-size: 40px 40px;
            pointer-events: none;
        }}
        .pred-hero-main {{
            position: relative;
            z-index: 1;
            max-width: 600px;
        }}
        .pred-eyebrow {{
            display: inline-block;
            font-size: 11px;
            font-weight: 700;
            letter-spacing: 0.08em;
            text-transform: uppercase;
            padding: 5px 10px;
            border-radius: 6px;
            background-color: rgba(255,255,255,0.14);
            border: 1px solid rgba(255,255,255,0.2);
            color: var(--on-primary);
            margin-bottom: 12px;
        }}
        .pred-hero h1 {{
            font-family: var(--font-display);
            font-size: 28px;
            font-weight: 700;
            line-height: 1.2;
            letter-spacing: -0.02em;
            margin: 0 0 8px;
            color: var(--on-primary);
        }}
        .pred-hero p {{
            font-size: 14px;
            line-height: 1.55;
            color: rgba(255,255,255,0.84);
            margin: 0;
        }}
        .pred-hero-kpis {{
            position: relative;
            z-index: 1;
            display: grid;
            grid-template-columns: repeat(3, minmax(112px, 1fr));
            gap: 12px;
        }}
        .hero-kpi {{
            background-color: rgba(255,255,255,0.1);
            border: 1px solid rgba(255,255,255,0.18);
            border-radius: 10px;
            padding: 12px 14px;
            text-align: left;
        }}
        .hero-kpi-label {{
            font-size: 11px;
            font-weight: 600;
            text-transform: uppercase;
            letter-spacing: 0.05em;
            color: rgba(255,255,255,0.74);
            margin-bottom: 4px;
        }}
        .hero-kpi-value {{
            font-family: var(--font-display);
            font-size: 22px;
            font-weight: 700;
            color: var(--on-primary);
            line-height: 1.15;
        }}

        /* Simulator bar */
        .sim-bar {{
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 16px;
            flex-wrap: wrap;
            padding: 16px 20px;
            border-radius: 12px;
            background-color: var(--surface-muted);
            border: 1px solid var(--border);
            margin-bottom: 22px;
        }}
        .sim-identity {{
            display: flex;
            align-items: center;
            gap: 12px;
            flex-wrap: wrap;
        }}
        .sim-name {{
            font-family: var(--font-display);
            font-size: 17px;
            font-weight: 700;
            color: var(--ink);
            margin: 0;
        }}
        .rank-badge {{
            font-size: 12px;
            font-weight: 600;
            padding: 5px 10px;
            border-radius: 999px;
            background-color: var(--primary-50);
            border: 1px solid var(--primary-200);
            color: var(--primary-800);
        }}
        .rank-badge.sim {{
            background-color: var(--warning-bg);
            border-color: var(--warning-border);
            color: var(--warning);
        }}
        .sim-form {{
            display: flex;
            align-items: center;
            gap: 8px;
            flex-wrap: wrap;
        }}
        .sim-input {{
            font-family: var(--font-body);
            font-size: 14px;
            padding: 9px 12px;
            border: 1px solid var(--border);
            border-radius: 8px;
            background-color: var(--surface);
            color: var(--ink);
            width: 195px;
            transition: border-color 0.15s ease, box-shadow 0.15s ease;
        }}
        .sim-input.admin-id {{ width: 135px; }}
        .sim-input:focus {{
            border-color: var(--primary-600);
            box-shadow: 0 0 0 3px var(--primary-100);
            outline: none;
        }}
        .btn-sim {{
            font-family: var(--font-body);
            font-size: 14px;
            font-weight: 600;
            padding: 9px 18px;
            border-radius: 8px;
            border: 1px solid var(--primary-600);
            background-color: var(--primary-600);
            color: var(--on-primary);
            cursor: pointer;
            transition: background-color 0.15s ease;
        }}
        .btn-sim:hover {{ background-color: var(--primary-700); }}
        .btn-reset {{
            font-size: 13px;
            font-weight: 600;
            padding: 9px 14px;
            border-radius: 8px;
            border: 1px solid var(--border);
            background-color: var(--surface);
            color: var(--ink);
            text-decoration: none;
            transition: background-color 0.15s ease, border-color 0.15s ease;
        }}
        .btn-reset:hover {{
            background-color: var(--primary-50);
            border-color: var(--primary-200);
            color: var(--primary-700);
        }}

        /* Error / notice */
        .pred-alert {{
            padding: 14px 16px;
            border-radius: 10px;
            background-color: var(--danger-bg);
            border: 1px solid var(--danger-border);
            color: var(--danger);
            font-size: 14px;
            font-weight: 600;
            margin-bottom: 20px;
        }}

        /* Top 3 recommendations */
        .section-heading {{
            display: flex;
            align-items: baseline;
            justify-content: space-between;
            flex-wrap: wrap;
            gap: 8px;
            margin: 0 0 12px;
        }}
        .section-heading h2 {{
            font-family: var(--font-display);
            font-size: 17px;
            font-weight: 700;
            color: var(--ink);
            margin: 0;
        }}
        .section-heading span {{
            font-size: 13px;
            color: var(--muted-ink);
        }}
        .top3-grid {{
            display: grid;
            grid-template-columns: repeat(3, minmax(0, 1fr));
            gap: 14px;
            margin-bottom: 22px;
        }}
        .top3-card {{
            border: 1px solid var(--border);
            border-radius: 12px;
            padding: 16px 18px;
            background-color: var(--surface);
            display: flex;
            flex-direction: column;
            gap: 10px;
            border-top: 3px solid var(--primary-600);
        }}
        .top3-card-top {{
            display: flex;
            align-items: flex-start;
            justify-content: space-between;
            gap: 10px;
        }}
        .top3-rank-idx {{
            font-family: var(--font-mono);
            font-size: 12px;
            font-weight: 700;
            color: var(--muted-ink);
        }}
        .prob-pill {{
            font-size: 12px;
            font-weight: 700;
            padding: 4px 10px;
            border-radius: 999px;
            white-space: nowrap;
        }}
        .prob-pill.high {{
            background-color: var(--success-bg);
            color: var(--success);
            border: 1px solid var(--success-border);
        }}
        .prob-pill.med {{
            background-color: var(--warning-bg);
            color: var(--warning);
            border: 1px solid var(--warning-border);
        }}
        .prob-pill.low {{
            background-color: var(--danger-bg);
            color: var(--danger);
            border: 1px solid var(--danger-border);
        }}
        .top3-spec {{
            font-family: var(--font-display);
            font-size: 17px;
            font-weight: 700;
            color: var(--ink);
            line-height: 1.35;
        }}
        .top3-hosp {{
            font-size: 13px;
            color: var(--muted-ink);
        }}
        .top3-meta {{
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 8px;
            padding-top: 10px;
            border-top: 1px solid var(--border);
            font-size: 12px;
            color: var(--muted-ink);
        }}
        .top3-meta strong {{ color: var(--ink); }}

        /* KPI strip */
        .kpi-strip {{
            display: grid;
            grid-template-columns: repeat(4, minmax(0, 1fr));
            gap: 12px;
            margin-bottom: 24px;
        }}
        .kpi-tile {{
            border: 1px solid var(--border);
            border-radius: 12px;
            padding: 14px 16px;
            background-color: var(--primary-50);
        }}
        .kpi-tile.neutral {{ background-color: var(--surface); }}
        .kpi-tile.good {{ background-color: var(--success-bg); border-color: var(--success-border); }}
        .kpi-label {{
            font-size: 12px;
            font-weight: 600;
            color: var(--muted-ink);
            margin-bottom: 4px;
        }}
        .kpi-tile.good .kpi-label {{ color: var(--success); }}
        .kpi-val {{
            font-family: var(--font-display);
            font-size: 26px;
            font-weight: 700;
            color: var(--primary-800);
            line-height: 1.15;
        }}
        .kpi-tile.neutral .kpi-val {{ color: var(--ink); }}
        .kpi-tile.good .kpi-val {{ color: var(--success); }}

        /* Tabs */
        .tab-strip {{
            display: flex;
            gap: 8px;
            border-bottom: 1px solid var(--border);
            margin-bottom: 16px;
        }}
        .tab-btn {{
            display: inline-flex;
            align-items: center;
            gap: 8px;
            padding: 11px 18px;
            font-family: var(--font-body);
            font-size: 14px;
            font-weight: 600;
            color: var(--muted-ink);
            background: transparent;
            border: none;
            border-bottom: 2px solid transparent;
            cursor: pointer;
            margin-bottom: -1px;
            transition: color 0.15s ease, border-color 0.15s ease;
        }}
        .tab-btn:hover {{ color: var(--primary-700); }}
        .tab-btn.is-active {{
            color: var(--primary-700);
            border-bottom-color: var(--primary-600);
        }}
        .tab-count {{
            font-size: 12px;
            font-weight: 700;
            padding: 2px 8px;
            border-radius: 999px;
            background-color: var(--surface-muted);
            color: var(--muted-ink);
        }}
        .tab-btn.is-active .tab-count {{
            background-color: var(--primary-100);
            color: var(--primary-700);
        }}
        .tab-pane {{ display: none; }}
        .tab-pane.is-active {{ display: block; }}

        /* Toolbar */
        .toolbar-row {{
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 12px;
            flex-wrap: wrap;
            margin-bottom: 14px;
        }}
        .filter-group {{ display: flex; gap: 6px; flex-wrap: wrap; }}
        .chip-btn {{
            font-family: var(--font-body);
            font-size: 13px;
            font-weight: 600;
            padding: 7px 13px;
            border-radius: 999px;
            border: 1px solid var(--border);
            background-color: var(--surface);
            color: var(--muted-ink);
            cursor: pointer;
            transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
        }}
        .chip-btn:hover {{
            border-color: var(--primary-200);
            color: var(--primary-700);
            background-color: var(--primary-50);
        }}
        .chip-btn.is-active {{
            background-color: var(--primary-600);
            border-color: var(--primary-600);
            color: var(--on-primary);
        }}
        .search-inline {{
            font-family: var(--font-body);
            font-size: 14px;
            padding: 8px 14px;
            border: 1px solid var(--border);
            border-radius: 9px;
            background-color: var(--surface);
            color: var(--ink);
            min-width: 240px;
            transition: border-color 0.15s ease, box-shadow 0.15s ease;
        }}
        .search-inline:focus {{
            border-color: var(--primary-600);
            box-shadow: 0 0 0 3px var(--primary-100);
            outline: none;
        }}

        /* Predictions table */
        .table-wrap {{
            overflow-x: auto;
            border: 1px solid var(--border);
            border-radius: 12px;
            background-color: var(--surface);
        }}
        .pred-table {{
            width: 100%;
            border-collapse: collapse;
            font-size: 14px;
            min-width: 680px;
        }}
        .pred-table thead th {{
            background-color: var(--primary-700);
            color: var(--on-primary);
            font-weight: 600;
            font-size: 13px;
            text-align: left;
            padding: 12px 14px;
            white-space: nowrap;
        }}
        .pred-table tbody td {{
            padding: 12px 14px;
            border-top: 1px solid var(--border);
            vertical-align: middle;
            color: var(--ink);
        }}
        .pred-table tbody tr:hover {{ background-color: var(--primary-50); }}
        .idx-cell {{
            font-family: var(--font-mono);
            font-size: 13px;
            color: var(--muted-ink);
            width: 48px;
        }}
        .spec-cell {{ font-weight: 600; color: var(--ink); }}
        .prob-wrap {{
            display: flex;
            align-items: center;
            gap: 10px;
            min-width: 145px;
        }}
        .prob-track {{
            flex: 1;
            height: 8px;
            border-radius: 999px;
            background-color: var(--surface-muted);
            overflow: hidden;
        }}
        .prob-fill {{
            height: 100%;
            border-radius: 999px;
        }}
        .prob-wrap.high .prob-fill {{ background-color: var(--success); }}
        .prob-wrap.med .prob-fill {{ background-color: var(--warning); }}
        .prob-wrap.low .prob-fill {{ background-color: var(--danger); }}
        .prob-val {{
            font-size: 13px;
            font-weight: 700;
            width: 40px;
            text-align: right;
        }}
        .prob-wrap.high .prob-val {{ color: var(--success); }}
        .prob-wrap.med .prob-val {{ color: var(--warning); }}
        .prob-wrap.low .prob-val {{ color: var(--danger); }}
        .cohort-list {{ display: flex; gap: 5px; flex-wrap: wrap; }}
        .year-pill {{
            font-size: 11px;
            font-weight: 700;
            padding: 3px 8px;
            border-radius: 6px;
            border: 1px solid transparent;
        }}
        .year-pill.y2024 {{
            background-color: var(--surface-muted);
            color: var(--muted-ink);
            border-color: var(--border);
        }}
        .year-pill.y2025 {{
            background-color: var(--primary-50);
            color: var(--primary-700);
            border-color: var(--primary-200);
        }}
        .year-pill.y2026 {{
            background-color: var(--success-bg);
            color: var(--success);
            border-color: var(--success-border);
        }}
        .empty-row {{
            text-align: center;
            color: var(--muted-ink);
            padding: 28px 16px;
            font-size: 14px;
        }}
        .disclaimer-note {{
            margin-top: 18px;
            font-size: 12px;
            color: var(--muted-ink);
            line-height: 1.55;
            text-align: left;
        }}

        @media (max-width: 900px) {{
            .top3-grid {{ grid-template-columns: 1fr; }}
            .kpi-strip {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
            .pred-hero-kpis {{ width: 100%; }}
        }}
        @media (max-width: 640px) {{
            .container {{ padding: 16px 14px 24px; border-radius: 12px; }}
            .pred-hero {{ padding: 20px 18px; }}
            .pred-hero h1 {{ font-size: 22px; }}
            .pred-hero-kpis {{ grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }}
            .hero-kpi {{ padding: 10px 10px; }}
            .hero-kpi-value {{ font-size: 18px; }}
            .sim-input, .search-inline {{ width: 100%; min-width: 0; }}
            .sim-form {{ width: 100%; }}
        }}
    </style>
</head>
<body>
    <div class="container">
        <header class="header">
            <div class="header-content">
                <a href="/" style="text-decoration:none;">{cliniq_logo_light}</a>
                <div class="header-meta">
                    By <a href="https://t.me/Abdo_Hamdi6" target="_blank" rel="noopener noreferrer">Abdo Hamdy Aly</a>
                </div>
            </div>
            <div class="header-right">
                <span class="id-pill">ID: {{{{ current_user.student_id }}}}</span>
                <a href="/logout" class="logout-btn">Sign out</a>
            </div>
        </header>

        <nav class="nav-buttons" aria-label="Primary navigation">
            <a href="/?mode=search" class="nav-btn">My Result</a>
            <a href="/?mode=distance" class="nav-btn">How Far I Am</a>
            <a href="/?mode=need" class="nav-btn">How Much I Need</a>
            <a href="/residency?year=2026" class="nav-btn">Residency Matching</a>
            <a href="/residency/predict" class="nav-btn active">Residency Predictor</a>
            {{% if current_user.is_admin %}}
                <a href="/admin" class="nav-btn admin">Admin Panel</a>
            {{% endif %}}
        </nav>

        <section class="pred-hero" aria-label="Predictor overview">
            <div class="pred-hero-main">
                <span class="pred-eyebrow">2024–2026 Cohort Engine</span>
                <h1>Residency Predictor</h1>
                <p>Estimate match probability across specialties and hospitals using your cumulative rank and combined 2024, 2025, and 2026 placements.</p>
            </div>
            <div class="pred-hero-kpis">
                <div class="hero-kpi">
                    <div class="hero-kpi-label">Records</div>
                    <div class="hero-kpi-value tabular">{{{{ pred_dataset_stats.records_count }}}}</div>
                </div>
                <div class="hero-kpi">
                    <div class="hero-kpi-label">Unique Tracks</div>
                    <div class="hero-kpi-value tabular">{{{{ pred_dataset_stats.pairs_count }}}}</div>
                </div>
                <div class="hero-kpi">
                    <div class="hero-kpi-label">Active Rank</div>
                    <div class="hero-kpi-value tabular">{{{{ ('#' ~ active_rank) if active_rank else '—' }}}}</div>
                </div>
            </div>
        </section>

        <section class="sim-bar" aria-label="Rank simulator">
            <div class="sim-identity">
                {{% if student_name %}}
                    <h2 class="sim-name" dir="auto">{{{{ student_name }}}}</h2>
                {{% else %}}
                    <h2 class="sim-name">Rank Simulation</h2>
                {{% endif %}}
                {{% if actual_rank %}}
                    <span class="rank-badge tabular">Your Rank: #{{{{ actual_rank }}}}</span>
                {{% endif %}}
                {{% if is_simulating and active_rank %}}
                    <span class="rank-badge sim tabular">Simulating Rank #{{{{ active_rank }}}}</span>
                {{% endif %}}
            </div>
            <form class="sim-form" method="GET" action="/residency/predict">
                {{% if current_user.is_admin %}}
                    <input class="sim-input admin-id tabular" type="text" name="student_id" value="{{{{ target_student_id or '' }}}}" placeholder="Student ID" aria-label="Student ID">
                {{% endif %}}
                <input class="sim-input tabular" type="number" name="sim_rank" min="1" max="5000" value="{{{{ active_rank if is_simulating else '' }}}}" placeholder="Simulate rank (e.g. 25)" aria-label="Simulate rank">
                <button type="submit" class="btn-sim">Simulate</button>
                {{% if is_simulating and actual_rank %}}
                    <a href="/residency/predict{{{{ ('?student_id=' ~ target_student_id) if (current_user.is_admin and target_student_id != current_user.student_id) else '' }}}}" class="btn-reset">Reset to #{{{{ actual_rank }}}}</a>
                {{% endif %}}
            </form>
        </section>

        {{% if error %}}
            <div class="pred-alert" role="alert">{{{{ error }}}}</div>
        {{% endif %}}

        {{% if post_preds is not none %}}
            {{% if summary_top3 %}}
                <div class="section-heading">
                    <h2>Top Balanced With-Post Picks</h2>
                    <span>Ranked by combining match probability and historical competitiveness</span>
                </div>
                <div class="top3-grid">
                    {{% for p in summary_top3 %}}
                        {{% set pc = 'high' if p.probability >= 60 else ('med' if p.probability >= 30 else 'low') %}}
                        <div class="top3-card">
                            <div class="top3-card-top">
                                <span class="top3-rank-idx tabular">PICK #{{{{ loop.index }}}}</span>
                                <span class="prob-pill {{{{ pc }}}} tabular">{{{{ p.probability }}}}%</span>
                            </div>
                            <div class="top3-spec" dir="auto">{{{{ p.specialty }}}}</div>
                            <div class="top3-hosp" dir="auto">{{{{ p.hospital }}}}</div>
                            <div class="top3-meta">
                                <span>Historical Rank</span>
                                <strong class="tabular">{{{{ p.min_rank }}}} – {{{{ p.max_rank }}}}</strong>
                            </div>
                        </div>
                    {{% endfor %}}
                </div>
            {{% endif %}}

            <div class="kpi-strip">
                <div class="kpi-tile">
                    <div class="kpi-label">Evaluated Rank</div>
                    <div class="kpi-val tabular">#{{{{ active_rank }}}}</div>
                </div>
                <div class="kpi-tile neutral">
                    <div class="kpi-label">With Post Tracks</div>
                    <div class="kpi-val tabular">{{{{ post_preds|length }}}}</div>
                </div>
                <div class="kpi-tile neutral">
                    <div class="kpi-label">Without Post Tracks</div>
                    <div class="kpi-val tabular">{{{{ nopost_preds|length }}}}</div>
                </div>
                <div class="kpi-tile good">
                    <div class="kpi-label">High Chance (60%+)</div>
                    <div class="kpi-val tabular">{{{{ high_chance_total }}}}</div>
                </div>
            </div>

            <div class="tab-strip" role="tablist" aria-label="Post status">
                <button type="button" class="tab-btn is-active" role="tab" onclick="switchTab('post', this)">
                    <span>With Post</span>
                    <span class="tab-count tabular">{{{{ post_preds|length }}}}</span>
                </button>
                <button type="button" class="tab-btn" role="tab" onclick="switchTab('nopost', this)">
                    <span>Without Post</span>
                    <span class="tab-count tabular">{{{{ nopost_preds|length }}}}</span>
                </button>
            </div>

            <div id="pane-post" class="tab-pane is-active">
                <div class="toolbar-row">
                    <div class="filter-group">
                        <button type="button" class="chip-btn is-active" data-filter="all" onclick="setChip('post', 'all', this)">All</button>
                        <button type="button" class="chip-btn" data-filter="high" onclick="setChip('post', 'high', this)">&gt;= 60% Chance</button>
                        <button type="button" class="chip-btn" data-filter="2024" onclick="setChip('post', '2024', this)">2024</button>
                        <button type="button" class="chip-btn" data-filter="2025" onclick="setChip('post', '2025', this)">2025</button>
                        <button type="button" class="chip-btn" data-filter="2026" onclick="setChip('post', '2026', this)">2026</button>
                    </div>
                    <input class="search-inline" id="post-search" oninput="applyFilters('post')" placeholder="Filter specialty or hospital..." aria-label="Filter with-post specialties">
                </div>
                <div class="table-wrap">
                    <table id="tbl-post" class="pred-table">
                        <thead>
                            <tr>
                                <th>#</th>
                                <th>Specialty</th>
                                <th>Hospital</th>
                                <th>Match Chance</th>
                                <th>Historical Rank Range</th>
                                <th>Cohorts</th>
                            </tr>
                        </thead>
                        <tbody>
                            {{% for p in post_preds %}}
                                {{% set pc = 'high' if p.probability >= 60 else ('med' if p.probability >= 30 else 'low') %}}
                                <tr data-prob="{{{{ p.probability }}}}" data-spec="{{{{ p.specialty }}}} {{{{ p.hospital }}}}" data-yrs="{{{{ p.years|join(',') }}}}">
                                    <td class="idx-cell tabular">{{{{ loop.index }}}}</td>
                                    <td class="spec-cell" dir="auto">{{{{ p.specialty }}}}</td>
                                    <td dir="auto">{{{{ p.hospital }}}}</td>
                                    <td>
                                        <div class="prob-wrap {{{{ pc }}}}">
                                            <div class="prob-track"><div class="prob-fill" style="width: {{{{ p.probability }}}}%"></div></div>
                                            <span class="prob-val tabular">{{{{ p.probability }}}}%</span>
                                        </div>
                                    </td>
                                    <td class="tabular">{{{{ p.min_rank }}}} – {{{{ p.max_rank }}}}</td>
                                    <td>
                                        <div class="cohort-list">
                                            {{% for y in p.years %}}
                                                <span class="year-pill y{{{{ y }}}}">{{{{ y }}}}</span>
                                            {{% endfor %}}
                                        </div>
                                    </td>
                                </tr>
                            {{% else %}}
                                <tr><td colspan="6" class="empty-row">No with-post tracks found.</td></tr>
                            {{% endfor %}}
                        </tbody>
                    </table>
                </div>
            </div>

            <div id="pane-nopost" class="tab-pane">
                <div class="toolbar-row">
                    <div class="filter-group">
                        <button type="button" class="chip-btn is-active" data-filter="all" onclick="setChip('nopost', 'all', this)">All</button>
                        <button type="button" class="chip-btn" data-filter="high" onclick="setChip('nopost', 'high', this)">&gt;= 60% Chance</button>
                        <button type="button" class="chip-btn" data-filter="2024" onclick="setChip('nopost', '2024', this)">2024</button>
                        <button type="button" class="chip-btn" data-filter="2025" onclick="setChip('nopost', '2025', this)">2025</button>
                        <button type="button" class="chip-btn" data-filter="2026" onclick="setChip('nopost', '2026', this)">2026</button>
                    </div>
                    <input class="search-inline" id="nopost-search" oninput="applyFilters('nopost')" placeholder="Filter specialty or hospital..." aria-label="Filter without-post specialties">
                </div>
                <div class="table-wrap">
                    <table id="tbl-nopost" class="pred-table">
                        <thead>
                            <tr>
                                <th>#</th>
                                <th>Specialty</th>
                                <th>Hospital</th>
                                <th>Match Chance</th>
                                <th>Historical Rank Range</th>
                                <th>Cohorts</th>
                            </tr>
                        </thead>
                        <tbody>
                            {{% for p in nopost_preds %}}
                                {{% set pc = 'high' if p.probability >= 60 else ('med' if p.probability >= 30 else 'low') %}}
                                <tr data-prob="{{{{ p.probability }}}}" data-spec="{{{{ p.specialty }}}} {{{{ p.hospital }}}}" data-yrs="{{{{ p.years|join(',') }}}}">
                                    <td class="idx-cell tabular">{{{{ loop.index }}}}</td>
                                    <td class="spec-cell" dir="auto">{{{{ p.specialty }}}}</td>
                                    <td dir="auto">{{{{ p.hospital }}}}</td>
                                    <td>
                                        <div class="prob-wrap {{{{ pc }}}}">
                                            <div class="prob-track"><div class="prob-fill" style="width: {{{{ p.probability }}}}%"></div></div>
                                            <span class="prob-val tabular">{{{{ p.probability }}}}%</span>
                                        </div>
                                    </td>
                                    <td class="tabular">{{{{ p.min_rank }}}} – {{{{ p.max_rank }}}}</td>
                                    <td>
                                        <div class="cohort-list">
                                            {{% for y in p.years %}}
                                                <span class="year-pill y{{{{ y }}}}">{{{{ y }}}}</span>
                                            {{% endfor %}}
                                        </div>
                                    </td>
                                </tr>
                            {{% else %}}
                                <tr><td colspan="6" class="empty-row">No without-post tracks found.</td></tr>
                            {{% endfor %}}
                        </tbody>
                    </table>
                </div>
            </div>

            <p class="disclaimer-note">Estimates are modeled from historical 2024, 2025, and 2026 placement rank ranges only and are intended for guidance. Actual cutoffs vary each cohort based on seat counts and applicant preferences.</p>
        {{% endif %}}
    </div>

    <script>
        const activeChip = {{ post: 'all', nopost: 'all' }};

        function switchTab(tab, btn) {{
            document.querySelectorAll('.tab-pane').forEach(function (p) {{ p.classList.remove('is-active'); }});
            document.querySelectorAll('.tab-btn').forEach(function (b) {{ b.classList.remove('is-active'); }});
            document.getElementById('pane-' + tab).classList.add('is-active');
            btn.classList.add('is-active');
        }}

        function setChip(tab, filterType, btn) {{
            activeChip[tab] = filterType;
            document.querySelectorAll('#pane-' + tab + ' .chip-btn').forEach(function (b) {{ b.classList.remove('is-active'); }});
            btn.classList.add('is-active');
            applyFilters(tab);
        }}

        function applyFilters(tab) {{
            const chip = activeChip[tab] || 'all';
            const q = (document.getElementById(tab + '-search').value || '').toLowerCase().trim();
            document.querySelectorAll('#tbl-' + tab + ' tbody tr[data-prob]').forEach(function (r) {{
                const prob = parseInt(r.dataset.prob, 10);
                const yrs = r.dataset.yrs || '';
                const spec = (r.dataset.spec || '').toLowerCase();
                let matchChip = true;
                if (chip === 'high') matchChip = prob >= 60;
                else if (chip === '2024' || chip === '2025' || chip === '2026') matchChip = yrs.indexOf(chip) !== -1;
                const matchSearch = !q || spec.indexOf(q) !== -1;
                r.style.display = (matchChip && matchSearch) ? '' : 'none';
            }});
        }}
    </script>
</body>
</html>"""

# ---------------------------------------------------------
# 6. ROUTES
# ---------------------------------------------------------

@app.route('/register', methods=['GET', 'POST'])
def register():
    if current_user.is_authenticated:
        return redirect(url_for('main'))
    
    if request.method == 'POST':
        student_id = request.form.get('student_id').strip()
        password = request.form.get('password')
        
        if sheet1_df.empty:
            flash('Error: Database not loaded.')
            return redirect(url_for('register'))
            
        # 1. Check Admin
        if student_id.upper() == 'ADMIN':
            if not User.query.filter_by(student_id='ADMIN').first():
                new_admin = User(student_id='ADMIN', password=generate_password_hash(password), is_admin=True, has_paid=True)
                db.session.add(new_admin)
                db.session.commit()
            flash('Admin account recognized.', 'success')
            return redirect(url_for('login'))

        # 2. Check Excel
        if sheet1_df[sheet1_df['ID'] == student_id].empty:
            flash('Error: ID not found in records.', 'error')
            return redirect(url_for('register'))
            
        # 3. Check Duplicate
        if User.query.filter_by(student_id=student_id).first():
            flash('Account already exists.', 'error')
            return redirect(url_for('register'))

        # 4. Check Pre-Approved
        is_preapproved = False
        if PreApproved.query.filter_by(student_id=student_id).first():
            is_preapproved = True

        new_user = User(student_id=student_id, password=generate_password_hash(password), has_paid=is_preapproved)
        db.session.add(new_user)
        db.session.commit()
        
        flash('Registered successfully. Please login.', 'success')
        return redirect(url_for('login'))
        
    return render_template_string(register_html)

@app.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('main'))
    if request.method == 'POST':
        student_id = request.form.get('student_id').strip()
        if student_id.upper() == 'ADMIN': student_id = 'ADMIN'
        
        password = request.form.get('password')
        user = User.query.filter_by(student_id=student_id).first()
        
        if user and check_password_hash(user.password, password):
            login_user(user)
            return redirect(url_for('main'))
        flash('Invalid ID or Password.', 'error')
    return render_template_string(login_html)

@app.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('login'))

@app.route('/payment', methods=['GET'])
@login_required
def payment():
    if current_user.has_paid or current_user.is_admin:
        return redirect(url_for('main'))

    latest_sub = (
        PaymentSubmission.query
        .filter_by(user_id=current_user.id)
        .order_by(PaymentSubmission.created_at.desc())
        .first()
    )
    return render_template_string(
        payment_html,
        price_egp=PAYMENT_PRICE_EGP,
        original_price_egp=PAYMENT_ORIGINAL_PRICE_EGP,
        instapay_link=INSTAPAY_LINK,
        vfcash_link=VFCASH_LINK,
        vfcash_number=VFCASH_NUMBER,
        latest_submission=latest_sub,
    )

@app.route('/payment/verify', methods=['POST'])
@login_required
def verify_payment():
    if current_user.has_paid or current_user.is_admin:
        return jsonify({
            'status': 'approved',
            'unlocked': True,
            'amountEgp': PAYMENT_PRICE_EGP,
            'referenceNumber': None,
            'message': 'حسابك مفعّل بالفعل!',
        })

    if not _enforce_upload_rate_limit(current_user.id):
        return jsonify({
            'status': 'rejected',
            'unlocked': False,
            'message': 'لقد وصلت للحد الأقصى لمحاولات رفع الإيصالات في الساعة (6 محاولات). حاول بعد قليل.',
        }), 429

    payload = request.get_json(silent=True) or {}
    image_data_url = payload.get('imageDataUrl', '')
    try:
        mime_type, buf, b64 = _parse_data_url(image_data_url)
    except ValueError as err:
        return jsonify({'status': 'rejected', 'unlocked': False, 'message': str(err)}), 400

    image_sha256 = hashlib.sha256(buf).hexdigest()
    dup_by_hash = PaymentSubmission.query.filter_by(image_sha256=image_sha256).first()
    if dup_by_hash:
        if dup_by_hash.user_id == current_user.id and dup_by_hash.status in ('pending_review', 'flagged'):
            return jsonify({
                'status': dup_by_hash.status,
                'unlocked': False,
                'amountEgp': dup_by_hash.amount_egp,
                'referenceNumber': dup_by_hash.reference_number,
                'message': 'تم استلام هذا الإيصال بالفعل وهو قيد المراجعة اليدوية لتفعيل حسابك.',
            })
        return jsonify({
            'status': 'rejected',
            'unlocked': False,
            'message': 'صورة هذا الإيصال تم استخدامها مسبقاً ولا يمكن استخدامها أكثر من مرة.',
        }), 409

    extracted, evaluation = verify_instapay_receipt_image(b64, mime_type, expected_amount_egp=PAYMENT_PRICE_EGP)

    ref_num = evaluation['reference_number']
    if ref_num:
        dup_ref = PaymentSubmission.query.filter_by(reference_number=ref_num).first()
        if dup_ref:
            return jsonify({
                'status': 'rejected',
                'unlocked': False,
                'message': f'الرقم المرجعي ({ref_num}) مستخدم بالفعل في طلب سابق.',
            }), 409
    elif (
        evaluation['decision'] == 'approved'
        and extracted.get('senderInfo', '').strip()
        and extracted.get('transferDateRaw', '').strip()
    ):
        dup_sender = PaymentSubmission.query.filter_by(
            status='approved',
            sender_info=extracted['senderInfo'].strip()[:240],
            transfer_date=extracted['transferDateRaw'].strip()[:120],
            amount_egp=evaluation['amount_egp'],
        ).first()
        if dup_sender:
            evaluation['decision'] = 'pending_review'
            evaluation['reason'] = 'إيصال محتمل التكرار بنفس المرسل والتاريخ والمبلغ — للمراجعة.'

    final_status = evaluation['decision']
    sub = PaymentSubmission(
        user_id=current_user.id,
        amount_egp=evaluation['amount_egp'],
        expected_amount_egp=PAYMENT_PRICE_EGP,
        reference_number=ref_num,
        image_sha256=image_sha256,
        image_data_url=image_data_url.strip(),
        sender_info=(extracted.get('senderInfo') or '').strip()[:240] or None,
        receiver_matched=bool(evaluation['receiver_matched']),
        transfer_date=(extracted.get('transferDateRaw') or '').strip()[:120] or None,
        status=final_status,
        ai_confidence=int(evaluation['confidence']),
        ai_reason=(evaluation['reason'] or '')[:500] or None,
    )
    db.session.add(sub)
    if final_status == 'approved':
        current_user.has_paid = True
    db.session.commit()

    if final_status in ('approved', 'pending_review', 'flagged'):
        notify_telegram_payment(sub, current_user, buf, mime_type)

    if final_status == 'approved':
        msg = 'تم التحقق من إيصال التحويل وتفعيل حسابك بالكامل فوراً!'
    elif final_status == 'flagged':
        msg = 'تم استلام طلبك بنجاح وهو قيد التحقق اليدوي من الإدارة قبل التفعيل.'
    elif final_status == 'pending_review':
        msg = 'تم استلام إيصالك بنجاح وجارٍ مراجعته سريعاً من الإدارة لتفعيل حسابك بدون أي خطوات إضافية منك.'
    else:
        msg = evaluation['reason']

    return jsonify({
        'submissionId': sub.id,
        'status': final_status,
        'unlocked': final_status == 'approved',
        'amountEgp': evaluation['amount_egp'],
        'referenceNumber': ref_num,
        'message': msg,
    })

@app.route('/admin', methods=['GET', 'POST'])
@login_required
def admin_panel():
    if not current_user.is_admin: return "Access Denied", 403
    
    requests = Payment.query.filter_by(status='Pending').all()
    all_subs = PaymentSubmission.query.order_by(PaymentSubmission.created_at.desc()).limit(100).all()
    priority_order = {'flagged': 0, 'pending_review': 1, 'rejected': 2, 'approved': 3}
    submissions = sorted(all_subs, key=lambda s: priority_order.get(s.status, 9))
    return render_template_string(
        admin_html,
        requests=requests,
        submissions=submissions,
        reset_link=None,
        reset_link_student_id=None,
    )

@app.route('/admin/generate-reset-link', methods=['POST'])
@login_required
def generate_reset_link():
    if not current_user.is_admin: return redirect(url_for('main'))
    sid = (request.form.get('student_id') or '').strip()
    user = User.query.filter_by(student_id=sid).first()
    if not user:
        flash(f'Student ID {sid} is not registered yet.', 'error')
        return redirect(url_for('admin_panel'))

    tok = secrets.token_urlsafe(32)
    reset_row = PasswordResetToken(
        token=tok,
        user_id=user.id,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=24),
    )
    db.session.add(reset_row)
    db.session.commit()

    link = _external_https_url('reset_password_with_token', token=tok)
    requests = Payment.query.filter_by(status='Pending').all()
    all_subs = PaymentSubmission.query.order_by(PaymentSubmission.created_at.desc()).limit(100).all()
    priority_order = {'flagged': 0, 'pending_review': 1, 'rejected': 2, 'approved': 3}
    submissions = sorted(all_subs, key=lambda s: priority_order.get(s.status, 9))
    return render_template_string(
        admin_html,
        requests=requests,
        submissions=submissions,
        reset_link=link,
        reset_link_student_id=user.student_id,
    )

@app.route('/reset-password/<token>', methods=['GET', 'POST'])
def reset_password_with_token(token):
    tok_row = PasswordResetToken.query.filter_by(token=token).first()
    if not tok_row:
        return render_template_string(reset_password_html, invalid_reason='This password reset link is invalid.'), 404
    if tok_row.used_at is not None:
        return render_template_string(reset_password_html, invalid_reason='This password reset link has already been used.'), 400
    exp = tok_row.expires_at
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    if exp < datetime.now(timezone.utc):
        return render_template_string(reset_password_html, invalid_reason='This password reset link has expired. Ask the admin for a new link.'), 400

    user = db.session.get(User, tok_row.user_id)
    if not user:
        return render_template_string(reset_password_html, invalid_reason='Account not found.'), 404

    if request.method == 'POST':
        new_pw = request.form.get('password') or ''
        confirm_pw = request.form.get('confirm_password') or ''
        if len(new_pw) < 4:
            return render_template_string(reset_password_html, invalid_reason=None, student_id=user.student_id, error_msg='Password must be at least 4 characters.')
        if new_pw != confirm_pw:
            return render_template_string(reset_password_html, invalid_reason=None, student_id=user.student_id, error_msg='Passwords do not match.')
        user.password = generate_password_hash(new_pw)
        tok_row.used_at = datetime.now(timezone.utc)
        db.session.commit()
        login_user(user)
        return redirect(url_for('main'))

    return render_template_string(reset_password_html, invalid_reason=None, student_id=user.student_id, error_msg=None)

@app.route('/telegram/webhook', methods=['POST'])
def telegram_webhook():
    token, admin_chat_id = _telegram_config()
    update = request.get_json(silent=True) or {}

    # 1. Handle incoming text messages (reply keyboard button & commands)
    incoming = update.get('message')
    if incoming and token and admin_chat_id:
        from_id = str((incoming.get('from') or {}).get('id', ''))
        chat_id = str((incoming.get('chat') or {}).get('id', ''))
        text = str(incoming.get('text') or '').strip()

        if from_id == str(admin_chat_id) or chat_id == str(admin_chat_id):
            if text.startswith('/start') or text.startswith('/menu'):
                _telegram_api_json('sendMessage', {
                    'chat_id': chat_id,
                    'text': 'تم تفعيل لوحة التحكم لبوت CliniQ Ranking.\nاضغط على زر "إيرادات الموقع" في الأسفل لعرض الإيرادات في أي وقت.',
                    'reply_markup': _REVENUE_REPLY_KEYBOARD,
                })
            elif (
                text == _REVENUE_BUTTON_TEXT
                or text.startswith('/revenue')
                or text.startswith('/stats')
            ):
                report = _build_revenue_report()
                _telegram_api_json('sendMessage', {
                    'chat_id': chat_id,
                    'text': report,
                    'reply_markup': _REVENUE_INLINE_KEYBOARD,
                })
        return jsonify({'ok': True}), 200

    # 2. Handle inline button callbacks (approve/reject receipts & refresh revenue)
    cb = update.get('callback_query')
    if cb and token and admin_chat_id:
        cb_id = cb.get('id')
        from_id = str((cb.get('from') or {}).get('id', ''))
        msg = cb.get('message') or {}
        chat_id = str((msg.get('chat') or {}).get('id', ''))
        msg_id = msg.get('message_id')

        if from_id != str(admin_chat_id) and chat_id != str(admin_chat_id):
            if cb_id:
                _telegram_api_json('answerCallbackQuery', {'callback_query_id': cb_id, 'text': 'Unauthorized', 'show_alert': True})
            return jsonify({'ok': True}), 200

        data = str(cb.get('data') or '')
        if data == 'revenue:refresh':
            report = _build_revenue_report()
            if cb_id:
                _telegram_api_json('answerCallbackQuery', {'callback_query_id': cb_id, 'text': 'تم تحديث الإيرادات'})
            if chat_id and msg_id:
                _telegram_api_json('editMessageText', {
                    'chat_id': chat_id,
                    'message_id': msg_id,
                    'text': report,
                    'reply_markup': _REVENUE_INLINE_KEYBOARD,
                })
            return jsonify({'ok': True}), 200

        if ':' in data:
            action, raw_id = data.split(':', 1)
            try:
                sub_id = int(raw_id)
            except ValueError:
                sub_id = None

            if sub_id and action in ('approve', 'reject'):
                sub = db.session.get(PaymentSubmission, sub_id)
                if sub:
                    if action == 'approve':
                        sub.status = 'approved'
                        user = db.session.get(User, sub.user_id)
                        if user:
                            user.has_paid = True
                        decision_text = 'APPROVED'
                    else:
                        sub.status = 'rejected'
                        decision_text = 'REJECTED'
                    db.session.commit()
                    if cb_id:
                        _telegram_api_json('answerCallbackQuery', {'callback_query_id': cb_id, 'text': f'Submission {sub_id} {decision_text}'})
                    orig_caption = (msg.get('caption') or msg.get('text') or '').strip()
                    new_caption = f"{orig_caption}\n\nDecision: {decision_text}"[:1000]
                    if chat_id and msg_id:
                        if msg.get('photo'):
                            _telegram_api_json('editMessageCaption', {'chat_id': chat_id, 'message_id': msg_id, 'caption': new_caption, 'reply_markup': {'inline_keyboard': []}})
                        else:
                            _telegram_api_json('editMessageText', {'chat_id': chat_id, 'message_id': msg_id, 'text': new_caption, 'reply_markup': {'inline_keyboard': []}})
                elif cb_id:
                    _telegram_api_json('answerCallbackQuery', {'callback_query_id': cb_id, 'text': 'Submission not found'})
    return jsonify({'ok': True}), 200

@app.route('/admin/setup-telegram-webhook', methods=['POST'])
@login_required
def setup_telegram_webhook():
    if not current_user.is_admin: return redirect(url_for('main'))
    token, _ = _telegram_config()
    if not token:
        flash('TELEGRAM_BOT_TOKEN is not set in environment variables.', 'error')
        return redirect(url_for('admin_panel'))
    webhook_url = _external_https_url('telegram_webhook')
    res = _telegram_api_json('setWebhook', {'url': webhook_url})
    if res and res.get('ok'):
        _telegram_api_json('setMyCommands', {
            'commands': [
                {'command': 'start', 'description': 'إظهار زر إيرادات الموقع'},
                {'command': 'revenue', 'description': 'عرض إيرادات اليوم والإجمالي'},
            ]
        })
        flash(f'Telegram webhook connected to {webhook_url}', 'success')
    else:
        desc = (res or {}).get('description', 'Request failed')
        flash(f'Failed to set Telegram webhook: {desc}', 'error')
    return redirect(url_for('admin_panel'))

@app.route('/admin/submission/<int:sub_id>/approve')
@login_required
def approve_submission(sub_id):
    if not current_user.is_admin: return redirect(url_for('main'))
    sub = db.session.get(PaymentSubmission, sub_id)
    if sub:
        sub.status = 'approved'
        user = db.session.get(User, sub.user_id)
        if user:
            user.has_paid = True
        db.session.commit()
    return redirect(url_for('admin_panel'))

@app.route('/admin/submission/<int:sub_id>/reject')
@login_required
def reject_submission(sub_id):
    if not current_user.is_admin: return redirect(url_for('main'))
    sub = db.session.get(PaymentSubmission, sub_id)
    if sub:
        sub.status = 'rejected'
        db.session.commit()
    return redirect(url_for('admin_panel'))

# Pre-Approve Logic
@app.route('/admin/preapprove', methods=['POST'])
@login_required
def preapprove_id():
    if not current_user.is_admin: return redirect(url_for('main'))
    sid = request.form.get('student_id').strip()
    
    # 1. Check if user already registered -> Activate
    existing_user = User.query.filter_by(student_id=sid).first()
    if existing_user:
        existing_user.has_paid = True
        pay_req = Payment.query.filter_by(user_id=existing_user.id, status='Pending').first()
        if pay_req: pay_req.status = 'Approved'
        db.session.commit()
        flash(f'User {sid} activated.', 'success')
    else:
        # 2. Add to Whitelist
        if not PreApproved.query.filter_by(student_id=sid).first():
            db.session.add(PreApproved(student_id=sid))
            db.session.commit()
            flash(f'ID {sid} added to whitelist.', 'success')
        else:
            flash(f'ID {sid} is already whitelisted.', 'error')
            
    return redirect(url_for('admin_panel'))
@app.route('/admin/reset_password', methods=['POST'])
@login_required
def reset_password():
    # لازم يكون أدمن عشان يقدر يعمل الخطوة دي
    if not current_user.is_admin: 
        return redirect(url_for('main'))
    
    sid = request.form.get('student_id').strip()
    user = User.query.filter_by(student_id=sid).first()
    
    if user:
        # بنعمل تشفير للباسورد الجديد (123456) ونحفظه
        user.password = generate_password_hash('123456')
        db.session.commit()
        flash(f'تم تغيير باسورد الطالب {sid} بنجاح إلى 123456', 'success')
    else:
        flash(f'رقم الجلوس {sid} غير مسجل في الموقع!', 'error')
        
    return redirect(url_for('admin_panel'))

@app.route('/approve/<int:req_id>')
@login_required
def approve_payment(req_id):
    if not current_user.is_admin: return redirect(url_for('main'))
    req = Payment.query.get(req_id)
    if req:
        req.status = 'Approved'
        user = User.query.get(req.user_id)
        if user: user.has_paid = True
        db.session.commit()
    return redirect(url_for('admin_panel'))

# ---------------------------------------------------------
# 7. MAIN LOGIC (UPDATED MATH + ORIGINAL CHARTS)
# ---------------------------------------------------------
@app.route('/', methods=['GET', 'POST'])
@login_required
def main():
    if not current_user.has_paid and not current_user.is_admin:
        return redirect(url_for('payment'))

    student_id = current_user.student_id
    try:
        student_id = str(int(float(student_id)))
    except:
        pass
    mode = request.args.get('mode', 'search')
    
    result = None
    plot_url = None
    rank_progress_url = None
    percentile = None
    need_result = None
    distance_result = None

    # Constants
    CURRENT_TOTAL_MAX = 3630 
    FINAL_TOTAL_MAX = 4875
    REMAINING_MAX = 1245

    if mode == 'search':
        if not sheet1_df.empty:
            match = sheet1_df[sheet1_df['ID'] == student_id]
            if not match.empty:
                raw = match.iloc[0].to_dict()
                formatted = {}
                for k, v in raw.items():
                    if pd.isna(v):
                        formatted[k] = ''
                    elif isinstance(v, float):
                        if '%' in k or k.upper() in ['%', 'PERCENTAGE']:
                            formatted[k] = f"{round(v*100, 2)}%" if v <= 1 else f"{round(v, 2)}%"
                        elif v.is_integer():
                            formatted[k] = int(v)
                        else:
                            formatted[k] = round(v, 2)
                    else:
                        formatted[k] = v
                result = formatted
                
                # RESTORED PLOT 1 (Exact features)
                try:
                    total_scores = sheet1_df['TOTAL'].dropna()
                    student_score = raw.get('TOTAL')
                    if pd.notna(student_score):
                        percentile = round((total_scores < student_score).mean() * 100)
                        avg_score = total_scores.mean()
                        avg_pct = (avg_score / CURRENT_TOTAL_MAX) * 100
                        
                        plt.figure(figsize=(8, 5))
                        plt.hist(total_scores, bins=20, color='#66b3ff', edgecolor='black')
                        plt.axvline(student_score, color='orange', linestyle='solid', linewidth=2, label=f'Student Score: {student_score}')
                        plt.axvline(avg_score, color='black', linestyle='dashed', linewidth=2, label=f'Class Average ({round(avg_pct, 2)}%)')
                        
                        ymax = plt.gca().get_ylim()[1]
                        y_line = ymax * 0.7
                        plt.hlines(y_line, min(avg_score, student_score), max(avg_score, student_score), colors='red', linestyles='dashed', linewidth=2)
                        
                        mid_x = (student_score + avg_score) / 2
                        diff_pct = round(abs(student_score - avg_score) / CURRENT_TOTAL_MAX * 100, 1)
                        plt.text(mid_x, y_line + ymax * 0.03, f'{diff_pct}%', fontsize=10, fontweight='bold', ha='center', color='red')
                        
                        plt.plot([], [], 'r--', label='% above/below average') # Legacy label restoration
                        plt.xlabel('Scores')
                        plt.ylabel('Number of Students')
                        plt.title('Score Distribution with Student Highlighted')
                        plt.legend()
                        
                        buf = io.BytesIO()
                        plt.savefig(buf, format='png')
                        buf.seek(0)
                        plot_url = base64.b64encode(buf.getvalue()).decode('utf8')
                        buf.close()
                        plt.close()
                except Exception as e:
                    print(f"Plot 1 Error: {e}")

                # RESTORED PLOT 2 (Exact features + Arrows)
                try:
                    if not sheet2_df.empty:
                        rank_match = sheet2_df[sheet2_df['ID'] == student_id]
                        if not rank_match.empty:
                            rank_data = rank_match.iloc[0].to_dict()
                            rank_cols = {
                                "FIRST YEAR RANK": ("FIRST YEAR", "#e0f7fa"),
                                "SECOND YEAR RANK C": ("SECOND YEAR", "#fff3e0"),
                                "THIRD YEAR RANK C": ("THIRD YEAR", "#ede7f6"),
                                "FOURTH YEAR RANK C": ("FOURTH YEAR", "#d0e0ff"),
                            }
                            # ... (جزء Plot 2) ...
                            labels, values, colors = [], [], []
                            for col, (lbl, clr) in rank_cols.items():
                                val = rank_data.get(col)
                                if pd.notna(val):
                                    try:
                                        # إجبار القيمة إنها تكون رقم عشان نتفادى خطأ الـ string
                                        numeric_val = float(val)
                                        labels.append(lbl)
                                        values.append(numeric_val)
                                        colors.append(clr)
                                    except ValueError:
                                        pass # لو الخانة فاضية أو فيها كلام مش رقم، يتجاهلها
                                        
                            if labels:
                                plt.figure(figsize=(8, 5))
                                # ... (باقي كود الرسم زي ما هو) ...
                                plt.plot(labels, values, marker='o', linestyle='-', color='black', linewidth=2)
                                for i in range(len(labels)):
                                    plt.plot(labels[i], values[i], '3', markersize=10, color=colors[i])
                                    plt.text(labels[i], values[i]+0.5, f'{int(values[i])}', ha='center', va='top', fontsize=14, fontweight='bold', color='black', bbox=dict(boxstyle='round,pad=0.4', facecolor='white', edgecolor='black'))
                                    
                                    # Arrow Logic from original code
                                    if i > 0:
                                        change = values[i-1] - values[i]
                                        c_color = 'green' if change > 0 else 'red'
                                        sign = '+' if change > 0 else ''
                                        arrow = '⬆' if change > 0 else '⬇'
                                        mid_x = (i - 0.5)
                                        mid_y = (values[i-1] + values[i]) / 2
                                        plt.text(mid_x, mid_y + 2.5, f'{arrow} {sign}{abs(int(change))}', fontsize=11, fontweight='bold', color=c_color, ha='center', va='top', bbox=dict(boxstyle='round,pad=0.2', facecolor='white', edgecolor=c_color))

                                plt.ylabel('Cumulative Rank')
                                plt.title('Cumulative Progress Based on Class Rank')
                                plt.gca().invert_yaxis()
                                plt.grid(True)
                                
                                buf2 = io.BytesIO()
                                plt.savefig(buf2, format='png')
                                buf2.seek(0)
                                rank_progress_url = base64.b64encode(buf2.getvalue()).decode('utf8')
                                buf2.close()
                                plt.close()
                except Exception as e:
                    print(f"Plot 2 Error: {e}")

    elif mode == 'need' and request.method == 'POST':
        try:
            target_pct = float(request.form.get('target_percentage'))
            match = sheet1_df[sheet1_df['ID'] == student_id]
            if not match.empty:
                data = match.iloc[0]
                curr_total = data.get('TOTAL')
                if pd.notna(curr_total):
                    curr_pct = (curr_total / CURRENT_TOTAL_MAX) * 100
                    req_total_marks = (target_pct / 100) * FINAL_TOTAL_MAX
                    req_coming_marks = req_total_marks - curr_total
                    req_coming_pct = (req_coming_marks / REMAINING_MAX) * 100
                    
                    need_result = {
                        'student_name': data.get('NAME'),
                        'current_percentage': round(curr_pct, 2),
                        'target_percentage': target_pct,
                        'required_coming_score': round(req_coming_marks, 2),
                        'required_coming_percentage': round(req_coming_pct, 2)
                    }
        except: pass

    elif mode == 'distance' and request.method == 'POST':
        try:
            target_rank = int(request.form.get('target_rank'))
            match = sheet1_df[sheet1_df['ID'] == student_id]
            if not match.empty:
                curr_score = match.iloc[0]['TOTAL']
                if pd.notna(curr_score):
                    curr_rank = (sheet1_df['TOTAL'] > curr_score).sum() + 1
                    sorted_df = sheet1_df.sort_values('TOTAL', ascending=False).reset_index(drop=True)
                    if target_rank <= len(sorted_df):
                        target_score = sorted_df.iloc[target_rank - 1]['TOTAL']
                        if pd.notna(target_score):
                            diff = target_score - curr_score
                            distance_result = {
                                'student_name': match.iloc[0]['NAME'],
                                'current_rank': curr_rank,
                                'target_rank': target_rank,
                                'points_needed': round(diff, 2)
                            }
        except: pass

    return render_template_string(html_template, 
                                  mode=mode, result=result, plot_url=plot_url, 
                                  rank_progress_url=rank_progress_url, percentile=percentile,
                                  need_result=need_result, distance_result=distance_result)

@app.route('/residency')
@login_required
def residency_page():
    if not current_user.has_paid and not current_user.is_admin:
        return redirect(url_for('payment'))
    year = request.args.get('year', '2024')
    if year == '2026':
        df = residency_26_df
    elif year == '2025':
        df = residency_25_df
    else:
        df = residency_24_df
        
    results = []
    columns = []
    boast = 0
    no_boast = 0
    waiting_count = 0
    not_taken_count = 0
    
    if not df.empty:
        columns = [c for c in df.columns if not c.startswith('_')]
        raw_results = df.to_dict('records')
        
        for r in raw_results:
            cleaned_row = {}
            for col in columns:
                v = r.get(col, '')
                v_str = str(v).strip()
                if pd.isna(v) or v_str.lower() in ['nan', 'none', '-']:
                    cleaned_row[col] = ''
                else:
                    if isinstance(v, float) and v.is_integer():
                        cleaned_row[col] = int(v)
                    else:
                        cleaned_row[col] = v_str
            
            st = str(cleaned_row.get('STATUS', '')).strip()
            res = str(cleaned_row.get('RESIDENCY', '')).strip()
            wt = str(cleaned_row.get('WAITING', '')).strip()
            
            if st == 'بوست':
                cleaned_row['_row_class'] = 'row-boast'
                boast += 1
            elif st == 'بدون بوست' or (res and res not in ['ويتنج', 'لم يحضر', 'Waiting']):
                cleaned_row['_row_class'] = 'row-no-boast'
                no_boast += 1
            elif wt.lower() == 'waiting' or st in ['ويتنج', 'Waiting'] or res in ['ويتنج', 'Waiting']:
                cleaned_row['_row_class'] = 'row-waiting'
                waiting_count += 1
            else:
                cleaned_row['_row_class'] = 'row-not-taken'
                not_taken_count += 1
                
            results.append(cleaned_row)
            
    return render_template_string(
        residency_template,
        year=year,
        results=results,
        columns=columns,
        df_empty=df.empty,
        boast_count=boast,
        no_boast_count=no_boast,
        waiting_count=waiting_count,
        not_taken_count=not_taken_count
    )

@app.route('/residency/predict', methods=['GET', 'POST'])
@login_required
def residency_predict():
    if not current_user.has_paid and not current_user.is_admin:
        return redirect(url_for('payment'))

    records = _build_records(residency_24_df, residency_25_df, residency_26_df)
    valid_records = [r for r in records if r['status'] in ('بوست', 'بدون بوست')]
    pred_dataset_stats = {
        'records_count': len(valid_records),
        'pairs_count': len(set((r['specialty'], r['hospital']) for r in valid_records)),
        'post_records': sum(1 for r in valid_records if r['is_post']),
        'nopost_records': sum(1 for r in valid_records if not r['is_post']),
    }

    target_student_id = str(current_user.student_id).strip()
    try:
        target_student_id = str(int(float(target_student_id)))
    except (ValueError, TypeError):
        pass

    if current_user.is_admin:
        req_sid = (request.values.get('student_id') or '').strip()
        if req_sid:
            try:
                target_student_id = str(int(float(req_sid)))
            except (ValueError, TypeError):
                target_student_id = req_sid

    student_name = None
    actual_rank = None
    error = None

    if not sheet1_df.empty:
        match = sheet1_df[sheet1_df['ID'] == target_student_id]
        if not match.empty:
            student_data = match.iloc[0]
            name_val = student_data.get('NAME', '')
            student_name = '' if pd.isna(name_val) else str(name_val).strip()
            total_rank_val = student_data.get('TOTAL RANK')
            if total_rank_val is not None and pd.notna(total_rank_val):
                try:
                    actual_rank = int(float(total_rank_val))
                except (ValueError, TypeError):
                    actual_rank = None
            if actual_rank is None:
                total_val = student_data.get('TOTAL')
                if total_val is not None and pd.notna(total_val):
                    total_scores = sheet1_df['TOTAL'].dropna()
                    actual_rank = int((total_scores > total_val).sum()) + 1
        elif current_user.is_admin and request.values.get('student_id'):
            error = f'Student ID "{target_student_id}" was not found.'

    sim_rank_raw = (request.values.get('sim_rank') or '').strip()
    is_simulating = False
    active_rank = actual_rank

    if sim_rank_raw:
        try:
            parsed_sim = int(float(sim_rank_raw))
            if 1 <= parsed_sim <= 5000:
                active_rank = parsed_sim
                is_simulating = True
            else:
                error = 'Simulated rank must be between 1 and 5000.'
        except (ValueError, TypeError):
            error = 'Please enter a valid positive whole number to simulate a rank.'

    post_preds = None
    nopost_preds = None
    summary_top3 = []
    high_chance_total = 0

    if active_rank is not None:
        post_preds, nopost_preds = get_residency_predictions(
            active_rank, residency_24_df, residency_25_df, residency_26_df
        )
        summary_top3 = get_summary_top3(post_preds)
        high_chance_total = (
            sum(1 for p in post_preds if p['probability'] >= 60)
            + sum(1 for p in nopost_preds if p['probability'] >= 60)
        )
    elif error is None:
        error = 'Your cumulative rank is not available yet. You can still enter a rank above to simulate probabilities.'

    return render_template_string(
        predict_template,
        pred_dataset_stats=pred_dataset_stats,
        target_student_id=target_student_id,
        student_name=student_name,
        actual_rank=actual_rank,
        active_rank=active_rank,
        is_simulating=is_simulating,
        post_preds=post_preds,
        nopost_preds=nopost_preds,
        summary_top3=summary_top3,
        high_chance_total=high_chance_total,
        error=error,
    )

@app.route('/residency/download')
@login_required
def download_residency():
    if not current_user.has_paid and not current_user.is_admin:
        return redirect(url_for('payment'))
    year = request.args.get('year', '2024')
    filename = "26.csv" if year == '2026' else ("25.csv" if year == '2025' else "24.csv")
    base_dir = os.path.dirname(__file__) if '__file__' in globals() else '.'
    fpath = os.path.join(base_dir, filename)
    if os.path.exists(fpath):
        return send_file(fpath, as_attachment=True, download_name=f"residency_{year}.csv", mimetype='text/csv')
    return "File not found", 404

# ... (بعد باقي الـ Routes)

@app.route('/init-db')
def init_db():
    try:
        with app.app_context():
            db.create_all()
        return "تم إنشاء جداول قاعدة البيانات بنجاح! ✅"
    except Exception as e:
        return f"حدث خطأ: {e}"

if __name__ == '__main__':
    with app.app_context():
        db.create_all()
    app.run(debug=True)
