const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("proctorDesktop", {
  isDesktop: true,
  setExamLock: (locked) => ipcRenderer.invoke("proctor:set-exam-lock", Boolean(locked)),
  scanEnvironment: () => ipcRenderer.invoke("proctor:scan-environment"),
  closeProhibitedApps: (exes) => ipcRenderer.invoke("proctor:close-prohibited-apps", exes),
  closeAllBackgroundApps: () => ipcRenderer.invoke("proctor:close-prohibited-apps", []),
  onFocusLost: (callback) => {
    const listener = () => callback();
    ipcRenderer.on("proctor:focus-lost", listener);
    return () => ipcRenderer.removeListener("proctor:focus-lost", listener);
  },
});
