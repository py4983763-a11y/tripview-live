import os
import io
import json
import zipfile
from functools import wraps
from datetime import datetime
from werkzeug.security import generate_password_hash, check_password_hash
from flask import (
    Flask, render_template, request, redirect, url_for,
    session, jsonify, send_file, Response, flash
)
import config
from telemetry_engine import (
    load_all_gps_data, find_video_for_trip,
    analyze_trip_telemetry, generate_csv_report
)
from vision_engine import scan_video_frame_by_frame, start_background_preindexer

app = Flask(__name__)
app.secret_key = config.SECRET_KEY

gps_df = load_all_gps_data()
start_background_preindexer(gps_df, find_video_for_trip)

PROJECT_TEAM = "Priyanshu & Rahul"
DEPT_NAME = "School of Computer Science & Engineering"
DATA_PULL_PRICES = {
    "raw_trip": 99,
    "raw_video": 49,
    "analyzed_trip": 199,
    "analyzed_video": 99,
}


def load_users():
    if not os.path.exists(config.USERS_FILE):
        default_users = {
            "demo@tripview.io": {
                "name": "Priyanshu (Demo Analyst)",
                "password": generate_password_hash("demo123"),
                "role": "Lead Analyst"
            }
        }
        save_users(default_users)
        return default_users
    with open(config.USERS_FILE, "r") as f:
        return json.load(f)


def save_users(users):
    with open(config.USERS_FILE, "w") as f:
        json.dump(users, f, indent=2)


def is_guest_user(user):
    if not user:
        return True
    email = str(user.get("email", "")).strip().lower()
    name = str(user.get("name", "")).strip().lower()
    role = str(user.get("role", "")).strip().lower()
    return (
        email == "demo@tripview.io"
        or "demo" in email
        or "guest" in email
        or "demo" in name
        or "guest" in name
        or "guest" in role
    )


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if "user" not in session:
            return redirect(url_for("login_page", next=request.path))
        return f(*args, **kwargs)
    return decorated


def verified_login_required(f):
    """Blocks guest/demo users from accessing Data Pull and sends them to login."""
    @wraps(f)
    def decorated(*args, **kwargs):
        user = session.get("user")
        if not user or is_guest_user(user):
            flash("Login required: Please sign in with a registered account to access Data Pull.", "error")
            return redirect(url_for("login_page", next=request.path))
        return f(*args, **kwargs)
    return decorated


def discover_available_trips():
    """Dynamically discovers existing 25 trips and any future video + NMEA/CSV additions."""
    base_dir = os.path.dirname(os.path.abspath(__file__))
    video_dirs = [
        getattr(config, "VIDEO_DIR", None),
        os.path.join(base_dir, "static", "videos"),
        os.path.join(base_dir, "videos"),
    ]
    nmea_dirs = [
        getattr(config, "NMEA_DIR", None),
        os.path.join(base_dir, "nmea"),
        os.path.join(base_dir, "data", "nmea"),
        os.path.abspath(os.path.join(base_dir, "..")),
    ]
    csv_dirs = [
        getattr(config, "CACHE_DIR", None),
        os.path.join(base_dir, "data"),
        os.path.join(base_dir, "outputs"),
    ]

    trips_map = {}

    for vdir in video_dirs:
        if vdir and os.path.isdir(vdir):
            for fname in sorted(os.listdir(vdir)):
                if fname.lower().endswith((".mp4", ".avi", ".mov", ".mkv")):
                    raw_stem = os.path.splitext(fname)[0]
                    clean_id = raw_stem.replace("CH1-", "")
                    trips_map.setdefault(
                        clean_id,
                        {"id": clean_id, "video_path": None, "nmea_path": None, "csv_path": None}
                    )
                    if not trips_map[clean_id]["video_path"]:
                        trips_map[clean_id]["video_path"] = os.path.join(vdir, fname)

    for ndir in nmea_dirs:
        if ndir and os.path.isdir(ndir):
            for fname in sorted(os.listdir(ndir)):
                if fname.lower().endswith((".nmea", ".txt", ".log")):
                    stem = os.path.splitext(fname)[0].replace("CH1-", "")
                    if stem in trips_map and not trips_map[stem]["nmea_path"]:
                        trips_map[stem]["nmea_path"] = os.path.join(ndir, fname)

    for cdir in csv_dirs:
        if cdir and os.path.isdir(cdir):
            for fname in sorted(os.listdir(cdir)):
                if fname.lower().endswith(".csv"):
                    for tid in trips_map:
                        if tid in fname and not trips_map[tid]["csv_path"]:
                            trips_map[tid]["csv_path"] = os.path.join(cdir, fname)

    trips_list = []
    for tid in sorted(trips_map.keys()):
        item = trips_map[tid]
        item["has_video"] = bool(item["video_path"])
        item["has_nmea"] = bool(item["nmea_path"])
        item["has_csv"] = bool(item["csv_path"])
        trips_list.append(item)
    return trips_list


def _get_token_balance():
    if "data_pull_tokens" not in session:
        session["data_pull_tokens"] = 10
    return session["data_pull_tokens"]


@app.route("/")
def home_page():
    total_trips = int(gps_df["Filename"].nunique()) if not gps_df.empty else 0
    total_videos = len([f for f in os.listdir(config.VIDEO_DIR) if f.lower().endswith(".mp4")])
    return render_template("home.html", total_trips=total_trips, total_videos=total_videos)


@app.route("/login", methods=["GET", "POST"])
def login_page():
    next_url = request.args.get("next") or request.form.get("next") or url_for("explorer_page")
    if request.method == "POST":
        action = request.form.get("action")
        users = load_users()

        if action == "demo":
            session["user"] = {"email": "demo@tripview.io", "name": "Priyanshu (Demo)", "role": "Lead Analyst"}
            return redirect(url_for("explorer_page"))

        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if action == "register":
            name = request.form.get("name", "").strip() or "Fleet Analyst"
            if not email or not password:
                flash("Please provide both email and password.", "error")
            elif email in users:
                flash("Account already exists. Please sign in.", "error")
            else:
                users[email] = {
                    "name": name,
                    "password": generate_password_hash(password),
                    "role": "Data Analyst"
                }
                save_users(users)
                session["user"] = {"email": email, "name": name, "role": "Data Analyst"}
                return redirect(next_url)

        elif action == "login":
            user = users.get(email)
            if user and check_password_hash(user["password"], password):
                session["user"] = {"email": email, "name": user["name"], "role": user.get("role", "Analyst")}
                return redirect(next_url)
            else:
                flash("Invalid email or password.", "error")

    return render_template("login.html", next_url=next_url)


@app.route("/logout")
def logout():
    session.pop("user", None)
    return redirect(url_for("home_page"))


@app.route("/explorer")
@login_required
def explorer_page():
    return render_template("explorer.html")


@app.route("/events")
@login_required
def events_page():
    return render_template("events.html")


@app.route("/analytics")
@login_required
def analytics_page():
    return render_template("analytics.html")


@app.route("/data-pull", methods=["GET", "POST"])
@verified_login_required
def data_pull():
    balance = _get_token_balance()
    trips = discover_available_trips()
    submitted_req = None

    if request.method == "POST":
        requester_type = request.form.get("requester_type", "Student")
        access_mode = request.form.get("access_mode", "collaboration")
        if requester_type == "Organization / Enterprise":
            access_mode = "paid"

        req_record = {
            "id": f"REQ-{datetime.now().strftime('%Y%m%d-%H%M%S')}",
            "requester_name": request.form.get("requester_name", "").strip(),
            "email": request.form.get("email", "").strip(),
            "organization": request.form.get("organization", "").strip(),
            "requester_type": requester_type,
            "dataset_type": request.form.get("dataset_type", "raw"),
            "access_mode": access_mode,
            "unit_type": request.form.get("unit_type", "per_trip"),
            "quantity": int(request.form.get("quantity", 1)),
            "purpose": request.form.get("purpose", "").strip(),
            "terms_summary": (
                f"Academic Collaboration ({PROJECT_TEAM} & {DEPT_NAME} Credit)"
                if access_mode == "collaboration"
                else "Paid Basis"
            ),
            "created_at": datetime.now().isoformat(),
        }

        base_dir = os.path.dirname(os.path.abspath(__file__))
        data_dir = os.path.join(base_dir, "data")
        os.makedirs(data_dir, exist_ok=True)
        log_path = os.path.join(data_dir, "data_pull_requests.json")

        existing = []
        if os.path.exists(log_path):
            try:
                with open(log_path, "r", encoding="utf-8") as f:
                    existing = json.load(f)
            except Exception:
                existing = []

        existing.append(req_record)
        with open(log_path, "w", encoding="utf-8") as f:
            json.dump(existing, f, indent=2)

        submitted_req = req_record

    return render_template(
        "data_pull.html",
        project_team=PROJECT_TEAM,
        dept_name=DEPT_NAME,
        prices=DATA_PULL_PRICES,
        trips=trips,
        token_balance=balance,
        submitted_req=submitted_req,
        error_msg=None,
    )


@app.route("/data-pull/redeem", methods=["POST"])
@verified_login_required
def data_pull_redeem():
    balance = _get_token_balance()
    trip_id = request.form.get("trip_id", "").strip()
    bundle_type = request.form.get("bundle_type", "raw")
    cost = 10 if bundle_type == "analyzed" else 5

    trips = discover_available_trips()
    selected = next((t for t in trips if t["id"] == trip_id), None)

    if not selected:
        return render_template(
            "data_pull.html",
            project_team=PROJECT_TEAM,
            dept_name=DEPT_NAME,
            prices=DATA_PULL_PRICES,
            trips=trips,
            token_balance=balance,
            submitted_req=None,
            error_msg="Selected trip was not found.",
        )

    if balance < cost:
        return render_template(
            "data_pull.html",
            project_team=PROJECT_TEAM,
            dept_name=DEPT_NAME,
            prices=DATA_PULL_PRICES,
            trips=trips,
            token_balance=balance,
            submitted_req=None,
            error_msg=f"Insufficient coins ({balance} left, {cost} required). Submit the form above for bulk access.",
        )

    session["data_pull_tokens"] = balance - cost

    mem_zip = io.BytesIO()
    with zipfile.ZipFile(mem_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        if selected.get("video_path") and os.path.exists(selected["video_path"]):
            ext = os.path.splitext(selected["video_path"])[1] or ".mp4"
            zf.write(selected["video_path"], arcname=f"{trip_id}{ext}")

        if selected.get("nmea_path") and os.path.exists(selected["nmea_path"]):
            zf.write(selected["nmea_path"], arcname=f"{trip_id}.nmea")

        if bundle_type == "analyzed":
            if selected.get("csv_path") and os.path.exists(selected["csv_path"]):
                zf.write(selected["csv_path"], arcname=f"{trip_id}_analyzed.csv")
            possible_names = [f"CH1-{trip_id}.NMEA", f"{trip_id}.NMEA", f"{trip_id}.csv", trip_id]
            trip_rows = gps_df[gps_df["Filename"].isin(possible_names)].reset_index(drop=True)
            if not trip_rows.empty:
                analytics = analyze_trip_telemetry(trip_rows)
                video_name = find_video_for_trip(trip_id)
                cache_file = os.path.join(config.CACHE_DIR, f"{trip_id}_ai_v2.json")
                ai_data = None
                if os.path.exists(cache_file):
                    with open(cache_file, "r") as f:
                        ai_data = json.load(f)
                report_csv = generate_csv_report(trip_id, trip_rows, analytics, video_name, ai_data)
                zf.writestr(f"TripView_Analyst_Report_{trip_id}.csv", report_csv)

        citation_note = (
            f"TripView Sample Data Export\n"
            f"Trip ID: {trip_id}\n"
            f"Bundle: {bundle_type.upper()}\n"
            f"Project Leads: {PROJECT_TEAM}\n"
            f"Department: {DEPT_NAME}\n"
            f"Citation Policy: Please credit {PROJECT_TEAM} ({DEPT_NAME}) in any academic or research use.\n"
        )
        zf.writestr("README_CITATION.txt", citation_note)

    mem_zip.seek(0)
    return send_file(
        mem_zip,
        mimetype="application/zip",
        as_attachment=True,
        download_name=f"TripView_{trip_id}_{bundle_type}.zip",
    )


@app.route("/contact", methods=["GET", "POST"])
def contact_page():
    submitted = False
    if request.method == "POST":
        entry = {
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "name": request.form.get("name", ""),
            "email": request.form.get("email", ""),
            "subject": request.form.get("subject", ""),
            "message": request.form.get("message", "")
        }
        msgs = []
        if os.path.exists(config.MESSAGES_FILE):
            with open(config.MESSAGES_FILE, "r") as f:
                msgs = json.load(f)
        msgs.append(entry)
        with open(config.MESSAGES_FILE, "w") as f:
            json.dump(msgs, f, indent=2)
        submitted = True
    return render_template("contact.html", submitted=submitted)


@app.route("/api/routes")
@login_required
def get_routes():
    features = []
    for filename, group in gps_df.groupby("Filename", sort=False):
        trip_id = str(filename).replace("CH1-", "").replace(".NMEA", "").replace(".csv", "")
        coordinates = [[float(row["Lon"]), float(row["Lat"])] for _, row in group.iterrows()]
        features.append({
            "type": "Feature",
            "properties": {
                "trip_id": trip_id,
                "avg_speed": round(float(group["Speed"].mean()), 1)
            },
            "geometry": {"type": "LineString", "coordinates": coordinates}
        })
    return jsonify({"type": "FeatureCollection", "features": features})


@app.route("/api/all_events")
@login_required
def get_all_events():
    all_events = []
    for filename, group in gps_df.groupby("Filename", sort=False):
        group = group.reset_index(drop=True)
        trip_id = str(filename).replace("CH1-", "").replace(".NMEA", "").replace(".csv", "")
        video_name = find_video_for_trip(trip_id)
        analytics = analyze_trip_telemetry(group)

        for ev in analytics.get("events", []):
            all_events.append({
                "trip_id": trip_id,
                "video_file": video_name,
                "sec": ev["sec"],
                "type": ev["type"],
                "severity": ev["severity"],
                "detail": ev["detail"],
                "source": "Telemetry"
            })

        cache_file = os.path.join(config.CACHE_DIR, f"{trip_id}_ai_v2.json")
        if os.path.exists(cache_file):
            try:
                with open(cache_file, "r") as f:
                    ai_data = json.load(f)
                    for ev in ai_data.get("ai_events", []):
                        all_events.append({
                            "trip_id": trip_id,
                            "video_file": video_name,
                            "sec": ev["sec"],
                            "type": ev["type"],
                            "severity": ev["severity"],
                            "detail": ev["detail"],
                            "source": "AI Vision"
                        })
            except Exception:
                pass
    return jsonify({"events": all_events})


@app.route("/api/telemetry/<trip_id>")
@login_required
def get_trip_details(trip_id):
    possible_names = [f"CH1-{trip_id}.NMEA", f"{trip_id}.NMEA", f"{trip_id}.csv", trip_id]
    trip_rows = gps_df[gps_df["Filename"].isin(possible_names)].reset_index(drop=True)

    points = [{
        "sec": int(sec),
        "time": str(row.get("Time", "")).replace("+00:00", ""),
        "lat": round(float(row["Lat"]), 6),
        "lng": round(float(row["Lon"]), 6),
        "speed": round(float(row["Speed"]), 1)
    } for sec, row in trip_rows.iterrows()]

    video_name = find_video_for_trip(trip_id)
    analytics = analyze_trip_telemetry(trip_rows)

    cache_file = os.path.join(config.CACHE_DIR, f"{trip_id}_ai_v2.json")
    ai_data = None
    if os.path.exists(cache_file):
        with open(cache_file, "r") as f:
            ai_data = json.load(f)

    return jsonify({
        "trip_id": trip_id,
        "video_file": video_name,
        "points": points,
        "analytics": analytics,
        "ai_data": ai_data
    })


@app.route("/api/ai_scan/<trip_id>", methods=["POST"])
@login_required
def run_ai_video_scan(trip_id):
    video_name = find_video_for_trip(trip_id)
    if not video_name:
        return jsonify({"status": "error", "message": "No video file found for this trip."}), 404

    force = request.args.get("force") == "1"
    try:
        ai_data = scan_video_frame_by_frame(trip_id, video_name, force_rescan=force)
        return jsonify({"status": "success", "ai_data": ai_data})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route("/api/export/<trip_id>")
@login_required
def export_report(trip_id):
    possible_names = [f"CH1-{trip_id}.NMEA", f"{trip_id}.NMEA", f"{trip_id}.csv", trip_id]
    trip_rows = gps_df[gps_df["Filename"].isin(possible_names)].reset_index(drop=True)
    analytics = analyze_trip_telemetry(trip_rows)
    video_name = find_video_for_trip(trip_id)

    cache_file = os.path.join(config.CACHE_DIR, f"{trip_id}_ai_v2.json")
    ai_data = None
    if os.path.exists(cache_file):
        with open(cache_file, "r") as f:
            ai_data = json.load(f)

    csv_content = generate_csv_report(trip_id, trip_rows, analytics, video_name, ai_data)
    return Response(
        csv_content,
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment;filename=TripView_Analyst_Report_{trip_id}.csv"}
    )


@app.route("/videos/<filename>")
@login_required
def stream_video(filename):
    file_path = os.path.join(config.VIDEO_DIR, filename)
    if not os.path.exists(file_path):
        return "Video not found", 404
    as_download = request.args.get("download") == "1"
    return send_file(file_path, as_attachment=as_download, conditional=True)


if __name__ == "__main__":
    print(f"TripView Platform ready! Loaded {gps_df['Filename'].nunique()} trips.")
    app.run(debug=True, use_reloader=False, host="0.0.0.0", port=5000)