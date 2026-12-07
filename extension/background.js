
// Chronos Manifest V3 Service Worker

chrome.action.onClicked.addListener((tab) => {
  if (!tab?.id) return;

  // IMPORTANT: Open immediately during the user's click.
  chrome.sidePanel.open({ tabId: tab.id })
    .catch((error) => {
      console.error("Chronos side panel error:", error);
    });

  // Store tab information separately.
  chrome.storage.session.set({
    chronosActiveTab: {
      url: tab.url ?? "",
      title: tab.title ?? "",
      tabId: tab.id
    }
  }).catch((error) => {
    console.error("Chronos storage error:", error);
  });
});
