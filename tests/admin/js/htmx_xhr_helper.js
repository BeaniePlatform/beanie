// Shared jsdom XMLHttpRequest fake and XPathExpression shim for real
// htmx.min.js integration tests under tests/admin/js/.
function installFakeXhr(win, resolveSpec) {
  const requests = [];
  class FakeXHR {
    constructor() {
      this._headers = {};
      this.readyState = 0;
      this.status = 0;
      this.responseText = "";
      this.response = "";
      this.responseURL = "";
      this._resHeaders = {};
      this._listeners = {};
      this.upload = { addEventListener() {}, removeEventListener() {} };
    }
    addEventListener(type, fn) {
      (this._listeners[type] = this._listeners[type] || []).push(fn);
    }
    removeEventListener(type, fn) {
      this._listeners[type] = (this._listeners[type] || []).filter((f) => f !== fn);
    }
    _emit(type) {
      const evt = { target: this, type };
      if (typeof this["on" + type] === "function") {
        this["on" + type](evt);
      }
      for (const fn of this._listeners[type] || []) {
        fn(evt);
      }
    }
    open(method, url) {
      this._method = String(method).toUpperCase();
      this._url = url;
      this.responseURL = new win.URL(url, win.location.href).href;
      this.readyState = 1;
    }
    setRequestHeader(k, v) {
      this._headers[k.toLowerCase()] = v;
    }
    overrideMimeType() {}
    getResponseHeader(name) {
      return this._resHeaders[String(name).toLowerCase()] || null;
    }
    getAllResponseHeaders() {
      return Object.entries(this._resHeaders)
        .map(([k, v]) => k + ": " + v)
        .join("\r\n");
    }
    abort() {
      this.aborted = true;
      if (this._req) {
        this._req.aborted = true;
      }
      this._emit("abort");
    }
    send(body) {
      const req = {
        method: this._method,
        url: this._url,
        headers: { ...this._headers },
        body: body === undefined ? null : body,
      };
      requests.push(req);
      const spec = resolveSpec(req);
      if (spec && spec.hold) {
        // The request stays in flight until req.finish(spec) or abort().
        req.aborted = false;
        req.finish = (done) => this._finish(done);
        this._req = req;
        return;
      }
      this._finish(spec);
    }
    _finish(spec) {
      this.status = spec ? spec.status : 404;
      this.responseText = spec ? spec.body : "not found";
      this.response = this.responseText;
      this._resHeaders = {};
      if (spec && spec.headers) {
        for (const [k, v] of Object.entries(spec.headers)) {
          this._resHeaders[String(k).toLowerCase()] = v;
        }
      } else if (spec && spec.contentType !== undefined) {
        this._resHeaders["content-type"] = spec.contentType;
      }
      this.readyState = 4;
      this._emit("load");
      this._emit("loadend");
    }
  }
  win.XMLHttpRequest = FakeXHR;
  if (win.XPathExpression && win.XPathExpression.prototype) {
    const origEval = win.XPathExpression.prototype.evaluate;
    win.XPathExpression.prototype.evaluate = function (ctx, type, res) {
      return origEval.call(this, ctx, type === undefined ? 0 : type, res);
    };
  }
  return requests;
}

module.exports = { installFakeXhr };
