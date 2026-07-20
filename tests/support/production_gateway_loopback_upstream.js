'use strict';

// Test-only preload: preserve a real TLS socket while routing the exact production
// model authority to an ephemeral loopback provider owned by the contract test.
const https = require('https');
const net = require('net');
const tls = require('tls');

const originalRequest = https.request;
https.request = function loopbackExactProductionAuthority(options, ...rest) {
  const port = Number(process.env.AML_TEST_LOOPBACK_UPSTREAM_PORT);
  if (
    options !== null && typeof options === 'object' &&
    ['chatgpt.com', 'api.anthropic.com'].includes(options.hostname) &&
    options.port === 443 &&
    Number.isSafeInteger(port) && port >= 1024 && port <= 65535
  ) {
    return originalRequest.call(https, {
      ...options,
      hostname: '127.0.0.1',
      port,
      servername: 'chatgpt.com',
    }, ...rest);
  }
  throw new Error('hermetic gateway contract blocked a non-loopback HTTPS request');
};

const originalNetConnect = net.connect;
net.connect = function hermeticNetConnect(options, ...rest) {
  const host = options && typeof options === 'object'
    ? (options.hostname || options.host) : null;
  const port = options && typeof options === 'object' ? options.port : null;
  const loopbackPort = Number(process.env.AML_TEST_LOOPBACK_UPSTREAM_PORT);
  if (
    ['auth.openai.com', 'platform.claude.com'].includes(host) && port === 443 &&
    Number.isSafeInteger(loopbackPort) && loopbackPort >= 1024 && loopbackPort <= 65535
  ) {
    return originalNetConnect.call(net, {
      ...options,
      host: '127.0.0.1',
      port: loopbackPort,
    }, ...rest);
  }
  if (host === '127.0.0.1' || host === '::1' || host === 'localhost') {
    return originalNetConnect.call(net, options, ...rest);
  }
  throw new Error('hermetic gateway contract blocked a non-loopback TCP connection');
};

const originalTlsConnect = tls.connect;
tls.connect = function hermeticTlsConnect(options, ...rest) {
  const host = options && typeof options === 'object'
    ? (options.hostname || options.host) : null;
  if (host === '127.0.0.1' || host === '::1' || host === 'localhost') {
    return originalTlsConnect.call(tls, options, ...rest);
  }
  throw new Error('hermetic gateway contract blocked a non-loopback TLS connection');
};
