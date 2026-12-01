from flask_wtf import FlaskForm
from wtforms import PasswordField, SelectField, StringField, SubmitField, TextAreaField
from wtforms.validators import DataRequired, EqualTo, Length, Regexp

from .models import ROLES
from .services.users import EMAIL_PATTERN, PASSWORD_MAX_LENGTH, PASSWORD_MIN_LENGTH


def _required():
    return DataRequired("Câmp obligatoriu.")


def _email_validators():
    return [_required(), Length(max=255), Regexp(EMAIL_PATTERN, message="Adresa de email nu este validă.")]


def _password_validators():
    return [
        _required(),
        Length(
            min=PASSWORD_MIN_LENGTH,
            max=PASSWORD_MAX_LENGTH,
            message=f"Între {PASSWORD_MIN_LENGTH} și {PASSWORD_MAX_LENGTH} caractere.",
        ),
    ]


class LoginForm(FlaskForm):
    email = StringField("Email", validators=[_required(), Length(max=255)])
    password = PasswordField("Parola", validators=[_required(), Length(max=PASSWORD_MAX_LENGTH)])
    submit = SubmitField("Intră în cont")


class ResetRequestForm(FlaskForm):
    email = StringField("Email", validators=_email_validators())
    message = TextAreaField("Mesaj scurt pentru administrator", validators=[_required(), Length(max=255)])
    submit = SubmitField("Trimite cererea")


class UserForm(FlaskForm):
    name = StringField("Nume", validators=[_required(), Length(max=120)])
    email = StringField("Email", validators=_email_validators())
    role = SelectField("Rol", choices=list(ROLES.items()))
    password = PasswordField("Parola", validators=_password_validators())
    submit = SubmitField("Creează contul")


class EmailForm(FlaskForm):
    email = StringField("Adresa de email", validators=_email_validators(),
                        filters=[lambda value: value.strip() if value else value])
    submit = SubmitField("Salvează adresa")


class NewPasswordForm(FlaskForm):
    password = PasswordField("Parola nouă", validators=_password_validators())
    confirm = PasswordField(
        "Repetați parola", validators=[_required(), EqualTo("password", "Parolele nu coincid.")]
    )
    submit = SubmitField("Resetează parola")
