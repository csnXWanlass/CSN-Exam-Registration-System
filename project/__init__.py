from urllib.parse import quote_plus

import time
from datetime import datetime

from flask import Flask, app, request  # web framework
from sqlalchemy import and_, or_
from sqlalchemy.exc import SQLAlchemyError
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager
import os
from dotenv import find_dotenv, load_dotenv


db = SQLAlchemy()               # creates an SQLAlchemy object
login_manager = LoginManager()

# When complete_past_sessions() last ran (seconds on a clock that only counts up).
# It runs at most once a minute, so most page loads don't touch the database for it.
_last_complete_check = 0.0


def complete_past_sessions():
    """Mark every exam session that has already started as Complete.

    An Active session whose date and time have passed becomes Complete, and so does every
    Active registration for it. Cancelled sessions and cancelled registrations stay Cancelled.
    Nothing else in the site changes these statuses, so this runs before each page request
    (at most once a minute) from the hook in create_app().
    """
    global _last_complete_check
    if time.monotonic() - _last_complete_check < 60 and _last_complete_check != 0.0:
        return
    _last_complete_check = time.monotonic()

    from .models import Registrations, Sessions  # imported here to avoid a circular import

    now = datetime.now()   # the same clock the exam times were typed in (this computer's local time)
    # started = an earlier day, or today at or before the current time
    started = or_(
        Sessions.session_date < now.date(),
        and_(Sessions.session_date == now.date(), Sessions.session_time <= now.time()),
    )

    try:
        # 1. Sessions that have started
        db.session.execute(
            db.update(Sessions)
            .where(Sessions.status == 'Active', started)
            .values(status='Complete')
        )
        # 2. Active registrations for any Complete session
        db.session.execute(
            db.update(Registrations)
            .where(
                Registrations.status == 'Active',
                Registrations.session_id.in_(
                    db.select(Sessions.session_id).where(Sessions.status == 'Complete')
                ),
            )
            .values(status='Complete')
        )
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()   # the page still loads; the update is tried again in a minute


def create_app():
    app = Flask(__name__)

    load_dotenv()  # load environment variables from .env file into memory
    # Print the location of the .env file and the value MYSQL_DB for debugging purposes.
    # flush writes the output immediately instead of buffering it
    print("Reading", find_dotenv(), "| MYSQL_DB =", os.getenv("MYSQL_DB"), flush=True)
    
    app.config['SECRET_KEY'] = os.getenv('SECRET_KEY', 'dev-secret-key')
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

    mysql_host = os.getenv('MYSQL_HOST')  # pull the MySQL connection info from the .env file
    mysql_user = os.getenv('MYSQL_USER')
    mysql_password = os.getenv('MYSQL_PASSWORD')
    mysql_db = os.getenv('MYSQL_DB')

    # Dictionary of required MySQL environment variables and their values
    required_keys = {
        'MYSQL_HOST': mysql_host,
        'MYSQL_USER': mysql_user,
        'MYSQL_PASSWORD': mysql_password,
        'MYSQL_DB': mysql_db
    }
    # create a list of missing environment variables
    # output the key when the value is None or empty string
    #
    # required_keys.items() is a built-in method for dictionaries
    #     that returns a view object of the dictionary's key-value pairs
    missing_keys = [key for key, value in required_keys.items() if not value]

    # if there are missing environment variables, output an error code wiht needed keys
    if missing_keys:
        raise RuntimeError(f"Missing environment variables: {', '.join(missing_keys)}", flush=True)

    # flask_sqlalchemy: SQLALChemy_DATABASE_URI needed for SQLAlchemy to connect to the database.
    # FORMAT - dialect+driver://username:password@host:port/database
    app.config['SQLALCHEMY_DATABASE_URI'] = (
        # read mysql with pymysql driver, append username to URI
        f"mysql+pymysql://{required_keys['MYSQL_USER']}:"
        # quote_plus: fixes special characters in the password for the URI
        f"{quote_plus(required_keys['MYSQL_PASSWORD'])}@"
        # append host and database name to URI
        f"{required_keys['MYSQL_HOST']}/{required_keys['MYSQL_DB']}"
    )
    print("URI set:", 'SQLALCHEMY_DATABASE_URI' in app.config, flush=True)
    db.init_app(app)

    # This block creates a table if it doesn't exist in the database. Please do not use this.
    # USE THE SUPPLIED SQL!

    # with app.app_context():
    #     from .models import Users
    #     db.create_all()

    login_manager.init_app(app)  # connect Flask-Login to the app

    from .api import api  # imported here to avoid a circular import
    app.register_blueprint(api)  # plug the /api routes into the app

    # Before each page request, mark past exams Complete (see complete_past_sessions above).
    # Requests for CSS, images and other static files are skipped.
    @app.before_request
    def mark_past_sessions_complete():
        if request.endpoint != 'static':
            complete_past_sessions()

    return app