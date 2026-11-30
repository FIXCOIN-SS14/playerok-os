const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('api', {
  info: () => ipcRenderer.invoke('app:info'),
  relaunchElevated: () => ipcRenderer.invoke('app:relaunch'),
  disks: () => ipcRenderer.invoke('disks:list'),
  download: (url) => ipcRenderer.invoke('image:download', url),
  chooseImage: () => ipcRenderer.invoke('image:choose'),
  flash: (opts) => ipcRenderer.invoke('flash:start', opts),
  cancel: () => ipcRenderer.invoke('flash:cancel'),
  minimize: () => ipcRenderer.send('window:minimize'),
  close: () => ipcRenderer.send('window:close'),
  onProgress: (cb) => ipcRenderer.on('progress', (_e, payload) => cb(payload)),
  onLog: (cb) => ipcRenderer.on('log', (_e, message) => cb(message)),
});
