# Import Flask (the app) and request (the data the browser sends us)
from flask import Flask, request, render_template_string

# Create the web app
app = Flask(__name__)

# The HTML of the page. {{ url }} is replaced with a value from Python
PAGE = """
<!doctype html>
<meta charset="utf-8">
<title>Image Risk Checker</title>
<h1>Image Risk Checker</h1>

<form method="post">
  <input name="url" type="url" placeholder="https://example.com" required>
  <button>Scan</button>
</form>

{% if url %}
  <p>You entered: {{ url }}</p>
{% endif %}
"""

# Run index() for the home page, both on first visit (GET) and on submit (POST)
@app.route("/", methods=["GET", "POST"])
def index():
    # Read the form field called "url" (empty on the first visit)
    url = request.form.get("url", "")
    # Build the HTML and send it back to the browser
    return render_template_string(PAGE, url=url)

# Start the server only when this file is run directly
if __name__ == "__main__":
    app.run(debug=True)  # debug reloads on save; never use it on a public server