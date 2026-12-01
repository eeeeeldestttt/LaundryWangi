import os
from flask import Flask
from werkzeug.middleware.proxy_fix import ProxyFix

from config import SECRET_KEY
from routes_admin import admin_bp
from routes_publik import publik_bp
from storage import format_rupiah, format_waktu_indo

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)
app.secret_key = SECRET_KEY

app.jinja_env.filters["rupiah"] = format_rupiah
app.jinja_env.filters["waktu_indo"] = format_waktu_indo

app.register_blueprint(publik_bp)
app.register_blueprint(admin_bp)

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)