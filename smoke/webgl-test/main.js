// A one-window Electron app for smoke/p2-screen.py: see index.html.
const {app, BrowserWindow} = require('electron');

app.on('ready', () => {
  const window = new BrowserWindow({x: 0, y: 0, width: 1280, height: 720, frame: false, backgroundColor: '#202020'});
  window.loadURL('file://' + __dirname + '/index.html');
});
