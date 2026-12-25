"""The address book: names and positions that are used again and again."""

from access import admin_required, login_required
from flask import flash, redirect, render_template, request, url_for
from models import Contact, db


def register(app):
    @app.route("/contacts")
    @login_required
    def contacts():
        all_contacts = Contact.query.order_by(Contact.name).all()
        return render_template("contacts.html", contacts=all_contacts)

    @app.route("/contacts/add", methods=["POST"])
    @login_required
    @admin_required
    def add_contact():
        name = request.form.get("name", "").strip()
        c_type = request.form.get("type", "").strip()
        holder_name = request.form.get("holder_name", "").strip()
        position = request.form.get("position", "").strip()

        if name:
            contact = Contact(name=name, type=c_type if c_type else None, holder_name=holder_name, position=position)
            db.session.add(contact)
            db.session.commit()
            flash("Contact added successfully.", "success")
        else:
            flash("Name is required.", "danger")

        return redirect(url_for("contacts"))

    @app.route("/contacts/edit/<int:contact_id>", methods=["POST"])
    @login_required
    @admin_required
    def edit_contact(contact_id):
        contact = Contact.query.get_or_404(contact_id)
        contact.name = request.form.get("name", "").strip()
        c_type = request.form.get("type", "").strip()
        contact.type = c_type if c_type else None
        contact.holder_name = request.form.get("holder_name", "").strip()
        contact.position = request.form.get("position", "").strip()

        db.session.commit()
        flash("Contact updated successfully.", "success")
        return redirect(url_for("contacts"))

    @app.route("/contacts/delete/<int:contact_id>", methods=["POST"])
    @login_required
    @admin_required
    def delete_contact(contact_id):
        contact = Contact.query.get_or_404(contact_id)
        db.session.delete(contact)
        db.session.commit()
        flash("Contact deleted successfully.", "success")
        return redirect(url_for("contacts"))
