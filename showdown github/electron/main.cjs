const path = require('node:path');
const { app, BrowserWindow, shell, nativeImage } = require('electron');

const APP_URL = process.env.IAASUKA_APP_URL || 'http://127.0.0.1:5177';
const iconPath = path.join(__dirname, '..', 'assets', 'maraiste.png');

function loadIcon() {
  const icon = nativeImage.createFromPath(iconPath);
  return icon.isEmpty() ? undefined : icon;
}

function createWindow() {
  const icon = loadIcon();
  const win = new BrowserWindow({
    width: 1420,
    height: 900,
    minWidth: 1080,
    minHeight: 700,
    title: 'IAASUKA Next',
    backgroundColor: '#0b0f14',
    autoHideMenuBar: true,
    icon,
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });

  win.loadURL(APP_URL);

  win.webContents.setWindowOpenHandler(({ url }) => {
    shell.openExternal(url);
    return { action: 'deny' };
  });
}

app.whenReady().then(() => {
  const icon = loadIcon();
  if (icon && process.platform === 'darwin') {
    app.dock.setIcon(icon);
  }
  createWindow();

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });
});

app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') {
    app.quit();
  }
});
