# libraries
from flask import render_template, request, jsonify, session, redirect, url_for
from flask_login import current_user
from pydantic import ValidationError
from functools import wraps # adds a wrapper so we can redirect if not logged in
from datetime import datetime
from sqlalchemy import func, and_, or_
from sqlalchemy.exc import SQLAlchemyError
# import secrets -- UNUSED

# project files
from project import create_app, db  # call create_app funct and db obj from project/__init__.py
from project.models import Campus, Rooms, Users, Exams, Sessions, Registrations
from schemas_auth import UserRegister, UserLogin, TokenResponse

from helpers import (get_current_user, 
                     parse_date, 
                     login_required, 
                     role_required, 
                     inject_user,
                    )
from email_verification import make_token, read_token, send_verification_email


app = create_app()
app.config['SQLALCHEMY_ECHO'] = True  # For debug, lets you see queries.
app.context_processor(inject_user)  # Inject user info into render template returns



# flask.route: connects url to a function that will handle requests to that url
@app.route('/', methods=['GET'])
def Index():
    print(db.session.scalar(db.text("SELECT DATABASE()")))
    print(db.session.execute(db.text("DESCRIBE exam_sessions")).all())

    # Pass user role for appropriate redirection
    user = get_current_user()
    return render_template('index.html')

@app.route('/about', methods=['GET'])
def about_page():
    return jsonify({'message': 'About!'})

@app.route('/contact', methods=['GET'])
def contact_page():
    return jsonify({'message': 'Contact!'})



# THIS LOGIN/REGISTRATION PAGES & FUNCTIONS ARE VERY VIBE-CODED, VALIDATE US!!!!
# Login page is a GET request, so it will return the login.html template
@app.route('/login', methods=['GET'])
def login_page():
    return render_template('login.html')


#Login page is a POST request, so it will validate the data and log the user in.
@app.route('/login', methods=['POST'])
def login():
    try:
        # makes sure email and password are valid, returns a 400 error if not
        data = UserLogin.model_validate(request.get_json())
    except ValidationError as e:
        return jsonify(e.errors(include_context=False)), 400

    # searches for user in the database
    user = db.session.scalar(db.select(Users).filter_by(email=data.email))
    # if the user is not found or the password is incorrect, return a 401 error
    if not user or user.password != data.password:
        return jsonify(error="Incorrect email or password"), 401

    session['user_id'] = user.user_id  # stores the user_id in the session cookie, which is used to track the logged-in user
    return jsonify(message="Logged in"), 200




@app.route('/logout')
def logout():
    session.clear()  # Clear session cookie
    return redirect(url_for('Index'))  # redirect to the index page after logout




@app.route('/register', methods=['GET'])
def register_page():
    return render_template('register.html')


@app.route("/register", methods=['POST'])
def register():
    try:
        data = UserRegister.model_validate(request.get_json())
    # pydantic: ValidationError is raised when the data does not match the model's schema
    except ValidationError as e:
        return jsonify(e.errors(include_context=False)), 400

    if db.session.scalar(db.select(Users).filter_by(email=data.email)):
        return jsonify(error="That email is already registered"), 409


    # unused variable
    # student_id = data.email.split("@")[0]           # the 10 digits before @student.csn.edu

    user = Users(first_name=data.first_name, last_name=data.last_name, email=data.email, 
                 password=data.password)
    db.session.add(user)
    db.session.commit()
    return jsonify(message="Account created"), 201



# Exam Registration pages

def build_session_options(rows, registered_ids):
    """Turn the rows from exam_selection() into a plain list the page's dropdowns are built from.

    rows           -- list of (session, exam, room, campus, proctor, taken) tuples
    registered_ids -- set of session IDs the student has booked (Active or Complete)

    Returns one dictionary per session the student could pick. Everything is text or a number,
    so the page can receive the list as JSON.
    """
    # Exams the student already has a booking for. Only one booking per exam is allowed,
    # so the page locks every session of these exams.
    registered_exam_ids = {
        exam.exam_id
        for exam_session, exam, room, campus, proctor, taken in rows
        if exam_session.session_id in registered_ids
    }

    options = []
    for exam_session, exam, room, campus, proctor, taken in rows:
        registered = exam_session.session_id in registered_ids

        # A full session is no longer offered (requirement 11), unless it is the
        # student's own booking, which they still want to see.
        if taken >= exam_session.capacity and not registered:
            continue

        day = exam_session.session_date
        clock = exam_session.session_time
        options.append({
            "session_id": exam_session.session_id,
            "exam_id": exam.exam_id,
            "subject": exam.subject,
            "level": exam.exam_level or "",
            "exam_name": exam.exam_name,
            "description": exam.description or "No description provided.",
            "campus": campus.name,
            "building": room.building,
            "room_id": room.room_id,
            "room_num": room.room_num,
            "date": day.isoformat(),
            "date_label": f"{day:%A, %B} {day.day}, {day.year}",
            "time": clock.strftime("%H:%M"),
            "time_label": clock.strftime("%I:%M %p").lstrip("0"),
            "proctor": f"{proctor.first_name} {proctor.last_name}",
            "capacity": exam_session.capacity,
            "open_seats": max(0, exam_session.capacity - taken),
            "registered": registered,
            "exam_registered": exam.exam_id in registered_exam_ids,
        })
    return options


@app.route('/exams', methods=['GET'])
@role_required('Student', page=True)  # redirect to home page to login and register
def exam_selection():
    # CHECK SITE SESSION #
    user = get_current_user()
    if user is None:
        session.clear()
        return redirect(url_for('Index'))

    user_id = user.user_id

    # passes whatever active registrations the user has on to the site
    # enables "You're already registered" button.
    registered_ids = set(db.session.scalars(
        db.select(Registrations.session_id).where(
            Registrations.student_id == user_id,
            Registrations.status != 'Cancelled',
        )
    ).all())

    # Sessions that have already started are never offered. (They are also marked Complete by
    # complete_past_sessions() in project/__init__.py; this keeps them out right away.)
    now = datetime.now()
    not_started = or_(
        Sessions.session_date > now.date(),
        and_(Sessions.session_date == now.date(), Sessions.session_time > now.time()),
    )

    # creates an query to be executed below
    query = (
        db.select(
            # select session, exam, room, campus, proctor objects & seat count
            Sessions,
            Exams,
            Rooms,
            Campus,
            Users,
            func.count(Registrations.session_id).label('taken'),
        )
        .select_from(Sessions)
        .join(Exams, Exams.exam_id == Sessions.exam_id)
        .join(Rooms, Rooms.room_id == Sessions.room_id)
        .join(Campus, Campus.campus_id == Rooms.campus_id)
        .join(Users, Users.user_id == Sessions.proctor_id)
        .outerjoin(
            Registrations,
            and_(
                Registrations.session_id == Sessions.session_id,
                Registrations.status == 'Active',
            ),
        )
        # Cancelled, Complete and already-started sessions are never offered to students
        .where(Sessions.status == 'Active', not_started)
        .group_by(Sessions.session_id)
        .order_by(
            Exams.subject.asc(),
            Exams.exam_level.asc(),
            Exams.exam_name.asc(),
            Sessions.session_date.asc(),
            Sessions.session_time.asc(),
        )
    )
    # returns a 6-element list of tuples with full rows as object elements, count at the end.
    # objects can be unpacked in html thx to flask integrating with Jinja2
    rows = db.session.execute(query).all()
    return render_template('exams.html', session_data=build_session_options(rows, registered_ids))

    
@app.route('/exams', methods=['POST'])
@login_required  # redirect to home page to login and register
def exam_registration():
    # IMPORTANT: all SQL Alchemy queries begin a transaction, which must be later committed
    
    max_exams = 3  # max number of exams a student can register for

    # helper: rollback table updates then build a json error response.
    def fail(message, error_code):
        db.session.rollback()  # End the transaction and release row lock
        return jsonify(error=message), error_code

    # flask: get user selection from browser, return data as a py dictionary
    data = request.get_json(silent=True) or {}
    try:
        # Try and extract exam_sessions.session_id from the dictionary
        session_id = int(data.get('session_id'))
    except (TypeError, ValueError):
        # Catch error if data is not an integer or is None.
        return fail('Invalid exam session.', 400)

    ## BEGIN TRANSACTION ##

    # CHECK IF SESSION EXISTS #
    # Lock the session row so two students can't take the last seat at the same time
    exam_session = db.session.execute(  # Lock lasts until commit() or rollback()
        db.select(Sessions)
        .where(Sessions.session_id == session_id)
        .with_for_update()  # MySQL's FOR UPDATE record lock.
    ).scalar_one_or_none()  # return a single Sessions object as exam_session if found
    if exam_session is None:
        return fail('Session not found.', 404)

    # CHECK THE SESSION IS STILL OPEN #
    # A session that was cancelled, completed, or has already started can't be booked,
    # even if someone sends the request without using the page.
    session_start = datetime.combine(exam_session.session_date, exam_session.session_time)
    if exam_session.status != 'Active' or session_start <= datetime.now():
        return fail('This session is no longer open for registration.', 409)

    # CHECK SITE SESSION #
    user = get_current_user()
    if user is None:
        session.clear()
        return fail('Your session expired. Please log in again.', 401)
    
    # CHECK IF STUDENT #
    # grab user_id from flask's session cookie & matches it w/database
    user = db.session.get(Users, int(session['user_id']))
    if user.role != 'Student':  # block faculty registration
        return fail('Only students can register for exams.', 403)


    # CHECK IF ALREADY REGISTERED #
    # Return a Registrations obj or None if nothing matches
    existing = db.session.execute(
        db.select(Registrations).where(
            Registrations.student_id == user.user_id,
            Registrations.session_id == session_id,
        )
    ).scalar_one_or_none()
    # checks if existing registration exists and is not cancelled.
    if existing and existing.status != 'Cancelled':
        return fail('You are already registered for this session.', 409)

    # 3-EXAM LIMIT #
    # return number of user's active registrations
    active_count = db.session.scalar(
        db.select(func.count()).select_from(Registrations).where(
            Registrations.student_id == user.user_id,
            Registrations.status == 'Active',
        )
    )
    # check against max_exams constant
    if active_count >= max_exams:
        return fail(f'You can register for at most {max_exams} exams.', 409)

    # CHECK CAPACITY #
    # return number of total active registrations for session
    taken = db.session.scalar(
        db.select(func.count()).select_from(Registrations).where(
            Registrations.session_id == session_id,
            Registrations.status == 'Active',
        )
    )
    # check result against capacity
    if taken >= exam_session.capacity:
        return fail('This session is full.', 409)

    # ADD/REACTIVATE REGISTRATION #
    if existing:
        # SQL Alchemy will automatically apply this change to all records in existing variable
        existing.status = 'Active'
    else:
        db.session.add(Registrations(student_id=user.user_id, session_id=session_id))

    try:
        db.session.commit()
    except SQLAlchemyError as e:
        db.session.rollback()
        return jsonify(error=str(e.orig)), 409

    ## END TRANSACION ##
        # CHECK E-MAIL CONFIRMED #
    if not user.email_verified:
        db.session.rollback()           # let go of any row lock first; sending an e-mail takes a few seconds
        send_verification_email(user)
        return jsonify(error=f"Confirm your e-mail first. We just sent a link to {user.email}. "
                             "Open it, then sign up for this exam again."), 403

    return jsonify(message='Registered!'), 201


# Reservation history page. The page's JavaScript fills itself in
# from the /api/registrations route in project/api.py.
@app.route('/history', methods=['GET'])
@role_required('Student', page=True)
def history_page():
    return render_template('history.html')

@app.route('/reports', methods=['GET'])
@role_required('Faculty', page=True)
def reports_page():
    return render_template('faculty_sessions2.html')

@app.route('/createsession', methods=['GET'])
@role_required('Faculty', True)
def create_session_page():
    return render_template('create_session_test2.html')


@app.route('/verify/<token>', methods=['GET'])
def verify_email(token):
    """Marks the account as confirmed if the link is real and less than 24 hours old."""
    data, problem = read_token(token)
    user = db.session.get(Users, data["user_id"]) if data else None
    if problem == "expired":
        message = "That link has expired. Sign up for an exam again and we'll e-mail you a new one."
    elif user is None or user.email != data["email"]:
        message = "That link doesn't work. Sign up for an exam again and we'll e-mail you a new one."
    else:
        if not user.email_verified:   # opening the link twice is fine
            user.email_verified = True
            db.session.commit()
        message = "Your e-mail is confirmed. You can sign up for exams now."
    return f'<p>{message}</p><p><a href="/">Back to the site</a></p>'

# Faculty reports page. This page also makes fetch calls to api.py

if __name__ == '__main__':
    app.run(debug=True)

""""

Syntax:

@app.get("/") Tells FastAPI that this function is the handler for GET requests to the root URL ("/").
def login(): Defines a function named read_root that will be called when a GET request is

////////////////////////////////////////////////////////////////////////////////////////////////

Arguments: UserLogin: This is a Pydantic model that defines the expected structure of the request body for the login endpoint. It includes fields for email and password.
db: Session = Depends(get_db): This argument uses FastAPI's dependency injection system to provide a database session to the function. 
The get_db function is called to create a new session, and FastAPI ensures that the session is properly closed after the request is processed.




@app.route("/login", methods=['POST'])
def login(data: UserLogin, db: Session = Depends(db.session)):
    user = db.query(User).filter(User.email == data.email).first()
    if not user or not verify_password(data.password, user.password):
        raise HTTPException(status_code=400, detail="Invalid credentials")

    #access_token = create_access_token(data={"sub": user.email}
    )
    return TokenResponse(
        access_token=access_token,
        token_type="bearer",
        user_name=user.name,
        user_email=user.email
    )
"""