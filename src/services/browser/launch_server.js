// Launch server for the shared persistent Camoufox browser.
//
// Reads one line of base64-encoded JSON launch options from stdin and hands it
// to playwright.firefox.launchServer with the private options `_sharedBrowser`
// (several Playwright clients share one pre-launched context) and
// `_userDataDir` (persistent profile). The playwright driver package path is
// passed as the second argv so this script works with any install layout.
//
// stdout protocol:
//   WS:<port>                     port, forwarded on the parent's own protocol
//   Websocket endpoint: <ws-url>  full endpoint for the client
//   LAUNCH_FAILED: <message>      launch error, exit code 1
//
// The process stays alive while stdin is open; closing stdin closes the
// browser server.

const driverPath = process.argv[2];

function fail(message) {
  // One line only: multi-line driver errors would break the parent's parsing.
  // Exit naturally (no process.exit) so the pipe write below is not truncated.
  console.log('LAUNCH_FAILED: ' + String(message).replace(/\s*\n\s*/g, ' '));
  process.exitCode = 1;
  process.stdin.destroy();
}

if (!driverPath) {
  fail('missing driver path argument');
} else {
  let playwright;
  try {
    playwright = require(driverPath);
  } catch (e) {
    fail('cannot load the playwright driver: ' + e.message);
  }
  if (playwright) main(playwright);
}

function main(playwright) {
  let server = null;
  let launching = false;
  let stdinClosed = false;
  let gotPayload = false;

  function shutdown() {
    if (!server) {
      fail('stop requested before the browser server was ready');
      return;
    }
    server.close().then(
      () => process.exit(0),
      () => process.exit(1),
    );
  }

  process.on('SIGTERM', () => {
    // The parent closes stdin first; a SIGTERM means that grace period failed.
    if (server) {
      server.close().then(
        () => process.exit(0),
        () => process.exit(1),
      );
      return;
    }
    process.exit(1);
  });

  process.stdin.setEncoding('utf-8');
  process.stdin.resume();
  let buffer = '';
  process.stdin.on('data', (chunk) => {
    if (gotPayload) return;
    buffer += chunk;
    const newline = buffer.indexOf('\n');
    if (newline === -1) return;
    gotPayload = true;
    launch(buffer.slice(0, newline).trim());
  });
  process.stdin.on('end', () => {
    stdinClosed = true;
    if (server) shutdown();
    // A launch still in flight shuts down once it settles; anything else ends.
    else if (!launching) fail('stdin closed before launch options arrived');
  });

  function launch(payload) {
    let options;
    try {
      options = JSON.parse(Buffer.from(payload, 'base64').toString('utf-8'));
    } catch (e) {
      fail('bad launch options payload: ' + e.message);
      return;
    }
    launching = true;
    playwright.firefox.launchServer(options).then(
      (launched) => {
        server = launched;
        const endpoint = server.wsEndpoint();
        console.log('WS:' + new URL(endpoint).port);
        console.log('Websocket endpoint: ' + endpoint);
        if (stdinClosed) shutdown();
      },
      (e) => fail(e && e.message ? e.message : String(e)),
    );
  }
}
