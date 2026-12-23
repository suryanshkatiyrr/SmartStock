from decimal import Decimal, InvalidOperation

from flask_wtf import FlaskForm
from wtforms import (
    BooleanField,
    DecimalField,
    IntegerField,
    PasswordField,
    SelectField,
    StringField,
    SubmitField,
    TextAreaField,
)
from wtforms.validators import DataRequired, Email, EqualTo, InputRequired, Length, NumberRange, Optional, Regexp


def _strip(value):
    return value.strip() if isinstance(value, str) else value


class LoginForm(FlaskForm):
    username = StringField(
        "Username or Email",
        filters=[_strip],
        validators=[DataRequired(message="Please enter your username or email."), Length(max=120)],
    )
    password = PasswordField(
        "Password",
        validators=[DataRequired(message="Please enter your password.")],
    )
    remember_me = BooleanField("Keep me signed in")
    submit = SubmitField("Sign In")


class RegisterForm(FlaskForm):
    full_name = StringField(
        "Full Name",
        filters=[_strip],
        validators=[DataRequired(message="Full name is required."), Length(min=2, max=120)],
    )
    business_name = StringField(
        "Shop / Business Name",
        filters=[_strip],
        validators=[Optional(), Length(min=2, max=150)],
    )
    username = StringField(
        "Username",
        filters=[_strip],
        validators=[
            DataRequired(message="Username is required."),
            Length(min=3, max=64),
            Regexp(
                r"^[A-Za-z0-9_.-]+$",
                message="Username may only contain letters, numbers, dots, hyphens, and underscores.",
            ),
        ],
    )
    email = StringField(
        "Email Address",
        filters=[_strip],
        validators=[
            DataRequired(message="Email address is required."),
            Email(message="Enter a valid email address."),
            Length(max=120),
        ],
    )
    password = PasswordField(
        "Password",
        validators=[
            DataRequired(message="Password is required."),
            Length(min=6, max=128, message="Password must be at least 6 characters."),
        ],
    )
    confirm_password = PasswordField(
        "Confirm Password",
        validators=[
            DataRequired(message="Please confirm your password."),
            EqualTo("password", message="Passwords must match."),
        ],
    )
    submit = SubmitField("Create Shop Account")


class CategoryForm(FlaskForm):
    name = StringField(
        "Category Name",
        filters=[_strip],
        validators=[DataRequired(message="Category name is required."), Length(min=2, max=80)],
    )
    description = TextAreaField("Description", filters=[_strip], validators=[Optional(), Length(max=500)])
    color = StringField(
        "Badge Color",
        default="#2563eb",
        filters=[_strip],
        validators=[Optional(), Regexp(r"^#[0-9A-Fa-f]{6}$", message="Color must be a valid 6-digit hex code.")],
    )
    submit = SubmitField("Save Category")


class ProductForm(FlaskForm):
    sku = StringField(
        "SKU",
        filters=[_strip],
        validators=[DataRequired(message="Product SKU is required."), Length(min=2, max=50)],
    )
    name = StringField(
        "Product Name",
        filters=[_strip],
        validators=[DataRequired(message="Product name is required."), Length(min=2, max=150)],
    )
    category_id = SelectField("Category", coerce=int, validators=[InputRequired(message="Select a category.")])
    purchase_price = DecimalField(
        "Purchase Price",
        places=2,
        validators=[
            InputRequired(message="Purchase price is required."),
            NumberRange(min=0, message="Purchase price cannot be negative."),
        ],
    )
    selling_price = DecimalField(
        "Selling Price",
        places=2,
        validators=[
            InputRequired(message="Selling price is required."),
            NumberRange(min=0, message="Selling price cannot be negative."),
        ],
    )
    quantity = IntegerField(
        "Available Quantity",
        validators=[
            InputRequired(message="Quantity is required."),
            NumberRange(min=0, message="Quantity cannot be negative."),
        ],
        default=0,
    )
    min_stock_level = IntegerField(
        "Minimum Stock Level",
        validators=[
            InputRequired(message="Minimum stock level is required."),
            NumberRange(min=0, message="Minimum stock level cannot be negative."),
        ],
        default=5,
    )
    description = TextAreaField("Description", filters=[_strip], validators=[Optional(), Length(max=1000)])
    is_active = BooleanField("Active for Sale", default=True)
    submit = SubmitField("Save Product")


class StockAdjustmentForm(FlaskForm):
    product_id = SelectField("Product", coerce=int, validators=[InputRequired(message="Please select a product.")])
    movement_type = SelectField(
        "Adjustment Type",
        choices=[
            ("IN", "Add Stock (Restock / Purchase)"),
            ("OUT", "Reduce Stock (Damage / Loss / Internal Use)"),
            ("ADJUSTMENT", "Set Exact Stock Count (Audit Correction)"),
        ],
        validators=[DataRequired()],
    )
    quantity = IntegerField(
        "Quantity",
        validators=[
            InputRequired(message="Quantity is required."),
            NumberRange(min=0, message="Quantity must be 0 or greater."),
        ],
    )
    reason = StringField(
        "Reason / Note",
        filters=[_strip],
        validators=[DataRequired(message="Please provide a reason for this stock movement."), Length(min=2, max=255)],
    )
    reference = StringField("Reference (PO / Note)", filters=[_strip], validators=[Optional(), Length(max=80)])
    submit = SubmitField("Apply Stock Update")


class CustomerForm(FlaskForm):
    name = StringField(
        "Customer Name",
        filters=[_strip],
        validators=[DataRequired(message="Customer name is required."), Length(min=2, max=120)],
    )
    phone = StringField(
        "Phone Number",
        filters=[_strip],
        validators=[DataRequired(message="Phone number is required."), Length(min=5, max=40)],
    )
    email = StringField(
        "Email Address",
        filters=[_strip],
        validators=[Optional(), Email(message="Enter a valid email address."), Length(max=120)],
    )
    address = TextAreaField("Address", filters=[_strip], validators=[Optional(), Length(max=500)])
    notes = TextAreaField("Notes", filters=[_strip], validators=[Optional(), Length(max=500)])
    submit = SubmitField("Save Customer")


class StoreSettingsForm(FlaskForm):
    business_name = StringField(
        "Business Name",
        filters=[_strip],
        validators=[DataRequired(message="Business name is required."), Length(min=2, max=150)],
    )
    business_tagline = StringField("Tagline", filters=[_strip], validators=[Optional(), Length(max=200)])
    business_email = StringField(
        "Business Email",
        filters=[_strip],
        validators=[DataRequired(), Email(message="Enter a valid business email."), Length(max=120)],
    )
    business_phone = StringField(
        "Business Phone",
        filters=[_strip],
        validators=[Optional(), Length(max=40)],
    )
    business_address = TextAreaField("Business Address", filters=[_strip], validators=[Optional(), Length(max=500)])
    tax_id = StringField("Tax / Registration ID", filters=[_strip], validators=[Optional(), Length(max=64)])
    currency_symbol = StringField(
        "Currency Symbol",
        filters=[_strip],
        validators=[DataRequired(), Length(min=1, max=8)],
    )
    default_tax_rate = DecimalField(
        "Default Tax Rate (%)",
        places=2,
        validators=[
            InputRequired(message="Tax rate is required."),
            NumberRange(min=0, max=100, message="Tax rate must be between 0 and 100."),
        ],
        default=Decimal("0.00"),
    )
    default_min_stock = IntegerField(
        "Default Low-Stock Alert Threshold",
        validators=[InputRequired(message="Threshold is required."), NumberRange(min=0, message="Must be 0 or greater.")],
        default=5,
    )
    enable_low_stock_alerts = BooleanField("Enable Low-Stock Alerts", default=True)
    enable_out_of_stock_alerts = BooleanField("Enable Out-of-Stock Alerts", default=True)
    invoice_footer = TextAreaField("Invoice Footer Note", filters=[_strip], validators=[Optional(), Length(max=500)])
    submit = SubmitField("Save Store Settings")


class ProfilePasswordForm(FlaskForm):
    full_name = StringField("Full Name", filters=[_strip], validators=[DataRequired(), Length(min=2, max=120)])
    email = StringField("Email Address", filters=[_strip], validators=[DataRequired(), Email(), Length(max=120)])
    current_password = PasswordField("Current Password", validators=[Optional()])
    new_password = PasswordField(
        "New Password",
        validators=[Optional(), Length(min=6, max=128, message="New password must be at least 6 characters.")],
    )
    confirm_new_password = PasswordField(
        "Confirm New Password",
        validators=[EqualTo("new_password", message="New passwords must match.")],
    )
    submit = SubmitField("Update Account")


def parse_decimal(value, default="0.00") -> Decimal:
    """Safely parse a numeric input into a 2-decimal-place Decimal."""
    try:
        return Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal(default)
