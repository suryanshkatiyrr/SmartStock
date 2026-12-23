from decimal import Decimal, InvalidOperation

from flask_wtf import FlaskForm
from flask_wtf.file import FileAllowed, FileField
from wtforms import (
    BooleanField,
    DateField,
    DecimalField,
    IntegerField,
    PasswordField,
    SelectField,
    StringField,
    SubmitField,
    TextAreaField,
)
from wtforms.validators import DataRequired, Email, EqualTo, InputRequired, Length, NumberRange, Optional, Regexp


PRODUCT_UNIT_CHOICES = [
    ("piece", "Piece"),
    ("kg", "Kilogram (kg)"),
    ("gram", "Gram (g)"),
    ("litre", "Litre (L)"),
    ("packet", "Packet"),
    ("box", "Box"),
    ("dozen", "Dozen"),
]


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
            Length(min=8, max=128, message="Password must be at least 8 characters."),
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
    parent_id = SelectField("Parent Category", coerce=int, default=0, validators=[Optional()])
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
    barcode = StringField(
        "Barcode (EAN / UPC)",
        filters=[_strip],
        validators=[Optional(), Length(max=64)],
    )
    name = StringField(
        "Product Name",
        filters=[_strip],
        validators=[DataRequired(message="Product name is required."), Length(min=2, max=150)],
    )
    category_id = SelectField("Category", coerce=int, validators=[InputRequired(message="Select a category.")])
    unit = SelectField(
        "Unit",
        choices=PRODUCT_UNIT_CHOICES,
        default="piece",
        coerce=lambda v: v if v else "piece",
        validators=[Optional()],
    )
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
    lead_time_days = IntegerField(
        "Lead Time Override (Days)",
        validators=[Optional(), NumberRange(min=0, max=365, message="Lead time must be 0-365 days.")],
    )
    safety_stock_days = IntegerField(
        "Safety Stock Buffer (Days)",
        validators=[Optional(), NumberRange(min=0, max=90, message="Safety buffer must be 0-90 days.")],
        default=3,
    )
    track_batches = BooleanField("Track Batches & Expiry Dates", default=False)
    image = FileField(
        "Product Image (PNG / JPG / WEBP)",
        validators=[Optional(), FileAllowed(["png", "jpg", "jpeg", "webp"], "Images only (PNG, JPG, WEBP).")],
    )
    remove_image = BooleanField("Remove current image", default=False)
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
    opening_balance = DecimalField(
        "Opening Balance (Udhaar)",
        places=2,
        default=Decimal("0.00"),
        validators=[Optional(), NumberRange(min=0, message="Opening balance cannot be negative.")],
    )
    credit_limit = DecimalField(
        "Credit Limit (Optional)",
        places=2,
        validators=[Optional(), NumberRange(min=0, message="Credit limit cannot be negative.")],
    )
    notes = TextAreaField("Notes", filters=[_strip], validators=[Optional(), Length(max=500)])
    submit = SubmitField("Save Customer")


class SupplierForm(FlaskForm):
    name = StringField(
        "Supplier Name",
        filters=[_strip],
        validators=[DataRequired(message="Supplier name is required."), Length(min=2, max=150)],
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
    tax_id = StringField("GST / Tax ID", filters=[_strip], validators=[Optional(), Length(max=64)])
    lead_time_days = IntegerField(
        "Default Lead Time (Days)",
        validators=[Optional(), NumberRange(min=0, max=365, message="Lead time must be 0-365 days.")],
        default=3,
    )
    address = TextAreaField("Address", filters=[_strip], validators=[Optional(), Length(max=500)])
    opening_balance = DecimalField(
        "Opening Payable Balance",
        places=2,
        default=Decimal("0.00"),
        validators=[Optional(), NumberRange(min=0, message="Opening balance cannot be negative.")],
    )
    notes = TextAreaField("Notes", filters=[_strip], validators=[Optional(), Length(max=500)])
    submit = SubmitField("Save Supplier")


class ProductBatchForm(FlaskForm):
    batch_number = StringField(
        "Batch / Lot #",
        filters=[_strip],
        validators=[DataRequired(message="Batch number is required."), Length(min=1, max=64)],
    )
    expiry_date = DateField("Expiry Date", format="%Y-%m-%d", validators=[Optional()])
    quantity = IntegerField(
        "Quantity",
        validators=[InputRequired(), NumberRange(min=1, message="Batch quantity must be at least 1.")],
    )
    cost_price = DecimalField(
        "Unit Cost",
        places=2,
        default=Decimal("0.00"),
        validators=[Optional(), NumberRange(min=0, message="Cost cannot be negative.")],
    )
    submit = SubmitField("Add Batch")


class LedgerPaymentForm(FlaskForm):
    amount = DecimalField(
        "Payment Amount",
        places=2,
        validators=[InputRequired(message="Amount is required."), NumberRange(min=0.01, message="Amount must exceed 0.")],
    )
    payment_method = SelectField(
        "Payment Method",
        choices=[
            ("Cash", "Cash"),
            ("UPI", "UPI"),
            ("Card", "Card"),
            ("Bank Transfer", "Bank Transfer"),
        ],
        validators=[DataRequired()],
    )
    reference = StringField("Reference / UTR #", filters=[_strip], validators=[Optional(), Length(max=80)])
    notes = StringField("Notes", filters=[_strip], validators=[Optional(), Length(max=255)])
    submit = SubmitField("Record Payment")


class ExpenseCategoryForm(FlaskForm):
    name = StringField(
        "Category Name",
        filters=[_strip],
        validators=[DataRequired(message="Category name is required."), Length(min=2, max=80)],
    )
    color = StringField(
        "Badge Color",
        default="#dc2626",
        filters=[_strip],
        validators=[Optional(), Regexp(r"^#[0-9A-Fa-f]{6}$", message="Color must be a valid 6-digit hex code.")],
    )
    submit = SubmitField("Add Expense Category")


class ExpenseForm(FlaskForm):
    expense_category_id = SelectField(
        "Expense Category", coerce=int, validators=[InputRequired(message="Select an expense category.")]
    )
    title = StringField(
        "Title / Description",
        filters=[_strip],
        validators=[DataRequired(message="Expense title is required."), Length(min=2, max=150)],
    )
    amount = DecimalField(
        "Amount",
        places=2,
        validators=[InputRequired(message="Amount is required."), NumberRange(min=0.01, message="Amount must exceed 0.")],
    )
    payment_method = SelectField(
        "Payment Method",
        choices=[
            ("Cash", "Cash"),
            ("UPI", "UPI"),
            ("Card", "Card"),
            ("Bank Transfer", "Bank Transfer"),
        ],
        validators=[DataRequired()],
    )
    expense_date = DateField("Expense Date", format="%Y-%m-%d", validators=[DataRequired()])
    reference = StringField("Reference / Bill #", filters=[_strip], validators=[Optional(), Length(max=80)])
    notes = TextAreaField("Notes", filters=[_strip], validators=[Optional(), Length(max=500)])
    submit = SubmitField("Save Expense")


class TeamMemberForm(FlaskForm):
    full_name = StringField(
        "Full Name",
        filters=[_strip],
        validators=[DataRequired(message="Full name is required."), Length(min=2, max=120)],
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
        validators=[DataRequired(), Email(), Length(max=120)],
    )
    role = SelectField(
        "Role",
        choices=[
            ("manager", "Manager"),
            ("cashier", "Cashier"),
            ("accountant", "Accountant"),
            ("staff", "Staff"),
        ],
        validators=[DataRequired()],
    )
    password = PasswordField(
        "Temporary Password",
        validators=[
            DataRequired(message="Password is required."),
            Length(min=8, max=128, message="Password must be at least 8 characters."),
        ],
    )
    submit = SubmitField("Add Team Member")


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
        validators=[Optional(), Length(min=8, max=128, message="New password must be at least 8 characters.")],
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
