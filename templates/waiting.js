// Страница ожидания оплаты.
// Каждые 2,5 сек спрашивает у сервера статус заказа (/order-status).
// Как только токен готов открывает Telegram. Через 3 минуты перестаёт ждать.

(function () {
  var POLL_INTERVAL_MS = 2500;
  var MAX_WAIT_MS = 3 * 60 * 1000;

  var root = document.getElementById("waiting");
  var statusUrl = root.dataset.statusUrl;
  var timeoutText = root.dataset.timeoutText;

  var title = document.getElementById("title");
  var msg = document.getElementById("msg");
  var btn = document.getElementById("btn");
  var spinner = document.getElementById("spinner");

  var deadline = Date.now() + MAX_WAIT_MS;

  // Убирает индикатор и показывает итоговый текст
  function finish(titleText, messageText) {
    spinner.hidden = true;
    title.textContent = titleText;
    msg.textContent = messageText;
  }

  function poll() {
    fetch(statusUrl, { cache: "no-store" })
      .then(function (response) {
        return response.ok ? response.json() : null;
      })
      .then(function (data) {
        // Оплата подтверждена открываем бота
        if (data && data.status === "ready") {
          finish(
            "Оплату підтверджено ✅",
            "Зараз відкриється Telegram. Якщо цього не сталося - натисніть кнопку."
          );
          btn.href = data.link;
          btn.hidden = false;
          window.location.href = data.link;
          return;
        }

        // Ссылка уже использована или доступ отозван
        if (data && (data.status === "used" || data.status === "unavailable")) {
          finish("Увага", data.message);
          return;
        }

        // status == "pending" вебхук ещё не пришёл
        retry();
      })
      .catch(retry);
  }

  function retry() {
    if (Date.now() < deadline) {
      setTimeout(poll, POLL_INTERVAL_MS);
    } else {
      finish("Ще трохи…", timeoutText);
    }
  }

  poll();
})();
