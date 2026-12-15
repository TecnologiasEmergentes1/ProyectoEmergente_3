// Ciudad Limpia - firmware del basurero (ESP32 + HC-SR04) para Wokwi.
// Publica en {MQTT_PREFIJO}/basurero/{BASURERO_ID}/nivel el mismo JSON que el
// simulador de Python:
//   {"id":1,"nivel_pct":72.5,"distancia_cm":27.5,"bateria_v":3.9,"ts":"2026-12-08T03:00:00Z"}
// Si el formato cambia, el servidor rechaza la lectura.
//
// Escucha las órdenes del servidor:
//   {prefijo}/basurero/{id}/recoleccion  (retenida) {"id":1,"asignacion_id":3,"ts":"..."}
//                                        vacía = ya no hay orden pendiente
//   {prefijo}/basurero/{id}/cancelacion  mismo formato, sin retener
// Con una orden pendiente se enciende el LED azul.
//
// Los proyectos wokwi/basurero1..5 comparten este archivo: solo cambian
// BASURERO_ID y ALTURA_CM (tests/test_wokwi.py lo verifica).

#include <WiFi.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>
#include <time.h>

// ================= Configuración de cada basurero =================
// ALTURA_CM debe ser igual a altura_cm en backend/db.py: 1 -> 100, 2 -> 120, 3 -> 80, 4 -> 100, 5 -> 100.
const int BASURERO_ID = 1;
const float ALTURA_CM = 100.0;

// Debe coincidir con MQTT_PREFIJO del servidor. Mientras el servidor no tenga
// prefijo configurable, usa "ciudadlimpia".
const char* MQTT_PREFIJO = "ciudadlimpia";
const unsigned long INTERVALO_MS = 5000;  // cada cuánto se mide y publica

// ================= Red =================
const char* WIFI_SSID = "Wokwi-GUEST";
const char* WIFI_PASS = "";
const int WIFI_CANAL = 6;  // en Wokwi conecta más rápido indicando el canal
const char* MQTT_HOST = "broker.hivemq.com";
const int MQTT_PUERTO = 1883;
const unsigned long REINTENTO_MS = 5000;  // espera entre intentos de Wi-Fi/MQTT

// ================= Pines =================
const int PIN_TRIG = 5;
const int PIN_ECHO = 18;
const int PIN_BATERIA = 34;  // ADC1: el ADC2 no funciona con el Wi-Fi activo
const int PIN_LED_VERDE = 25;
const int PIN_LED_AMARILLO = 26;
const int PIN_LED_ROJO = 27;
const int PIN_LED_AZUL = 32;  // recolección pendiente

// Mismos umbrales que backend/estados.py
const float UMBRAL_AMARILLO = 70.0;
const float UMBRAL_ROJO = 90.0;
// Mismo margen que backend/validacion.py: más allá, el servidor rechaza la lectura.
const float MARGEN_DISTANCIA_CM = 5.0;

const float BATERIA_MIN_V = 3.0;
const float BATERIA_MAX_V = 4.2;
const unsigned long ECO_TIMEOUT_US = 30000;  // ~5 m; más allá, sin eco
const unsigned long PARPADEO_MS = 400;       // LED rojo cuando el sensor falla
const time_t HORA_VALIDA = 1700000000;       // antes de esto, NTP no sincronizó

WiFiClient red;
PubSubClient mqtt(red);
char topico[96];
char topicoRecoleccion[96];
char topicoCancelacion[96];
unsigned long ultimaMedicion = 0;
unsigned long ultimoIntentoWifi = 0;
unsigned long ultimoIntentoMqtt = 0;
bool wifiAvisado = false;
bool ntpIniciado = false;

// Estado que muestran los LEDs (se refresca en cada vuelta de loop).
float nivelActual = 0;
bool sensorConFalla = false;
long asignacionPendiente = 0;  // 0 = sin orden de recolección

// ---------- Órdenes del servidor ----------
void recibirOrden(char* tema, byte* datos, unsigned int largo) {
  bool esRecoleccion = strcmp(tema, topicoRecoleccion) == 0;
  bool esCancelacion = strcmp(tema, topicoCancelacion) == 0;
  if (!esRecoleccion && !esCancelacion) return;

  // Mensaje vacío en recoleccion: el servidor borró la orden retenida
  // (vaciado registrado o asignación cancelada).
  if (largo == 0) {
    if (esRecoleccion && asignacionPendiente != 0) {
      Serial.printf("Orden %ld terminada\n", asignacionPendiente);
      asignacionPendiente = 0;
    }
    return;
  }

  JsonDocument doc;
  if (deserializeJson(doc, datos, largo)) {
    Serial.println("Orden ignorada: JSON inválido");
    return;
  }
  if (doc["id"] != BASURERO_ID || !doc["asignacion_id"].is<long>()) {
    Serial.println("Orden ignorada: no es para este basurero");
    return;
  }
  long asignacion = doc["asignacion_id"];

  if (esRecoleccion) {
    if (asignacion != asignacionPendiente) {
      asignacionPendiente = asignacion;
      Serial.printf("RECOLECCIÓN PENDIENTE: asignación %ld\n", asignacion);
    }
  } else if (asignacion == asignacionPendiente) {
    asignacionPendiente = 0;
    Serial.printf("Asignación %ld cancelada\n", asignacion);
  }
}

// ---------- Wi-Fi y MQTT sin bloquear ----------
void asegurarWifi() {
  if (WiFi.status() == WL_CONNECTED) {
    if (!wifiAvisado) {
      wifiAvisado = true;
      Serial.print("Wi-Fi conectado, IP ");
      Serial.println(WiFi.localIP());
    }
    if (!ntpIniciado) {
      ntpIniciado = true;
      configTime(0, 0, "pool.ntp.org", "time.google.com");  // UTC
    }
    return;
  }
  wifiAvisado = false;
  if (ultimoIntentoWifi != 0 && millis() - ultimoIntentoWifi < REINTENTO_MS) return;
  ultimoIntentoWifi = millis();
  Serial.println("Conectando Wi-Fi...");
  WiFi.disconnect();
  WiFi.begin(WIFI_SSID, WIFI_PASS, WIFI_CANAL);
}

void asegurarMqtt() {
  if (mqtt.connected()) return;
  if (ultimoIntentoMqtt != 0 && millis() - ultimoIntentoMqtt < REINTENTO_MS) return;
  ultimoIntentoMqtt = millis();
  // Id único: en Wokwi todos los ESP32 tienen la misma MAC, y dos clientes
  // con el mismo id se desconectan entre sí en el broker.
  char clienteId[48];
  snprintf(clienteId, sizeof(clienteId), "ciudadlimpia-b%d-%08lx",
           BASURERO_ID, (unsigned long)esp_random());
  Serial.print("Conectando MQTT... ");
  if (mqtt.connect(clienteId)) {
    Serial.println("listo");
    // Al suscribirse llega la orden retenida, si hay una pendiente.
    mqtt.subscribe(topicoRecoleccion);
    mqtt.subscribe(topicoCancelacion);
  } else {
    Serial.print("falló, estado ");
    Serial.println(mqtt.state());
  }
}

// ---------- Sensores ----------
// Distancia en cm, o -1 si el sensor no respondió.
float medirDistancia() {
  digitalWrite(PIN_TRIG, LOW);
  delayMicroseconds(2);
  digitalWrite(PIN_TRIG, HIGH);
  delayMicroseconds(10);
  digitalWrite(PIN_TRIG, LOW);
  unsigned long duracion = pulseIn(PIN_ECHO, HIGH, ECO_TIMEOUT_US);
  if (duracion == 0) return -1;
  return duracion * 0.0343 / 2.0;
}

float leerBateria() {
  return BATERIA_MIN_V + analogRead(PIN_BATERIA) / 4095.0 * (BATERIA_MAX_V - BATERIA_MIN_V);
}

float calcularNivel(float distancia) {
  // nivel = (H - d) / H * 100. Se limita a 0-100, pero la distancia se envía
  // tal cual: si supera H + 5 cm el servidor la rechaza y cuenta como falla.
  return constrain((ALTURA_CM - distancia) / ALTURA_CM * 100.0, 0.0, 100.0);
}

// Verde/amarillo/rojo según el nivel. Con falla del sensor (sin eco o distancia
// que el servidor rechaza) solo parpadea el rojo. Azul: recolección pendiente.
void actualizarLeds() {
  if (sensorConFalla) {
    bool encendido = (millis() / PARPADEO_MS) % 2 == 0;
    digitalWrite(PIN_LED_VERDE, LOW);
    digitalWrite(PIN_LED_AMARILLO, LOW);
    digitalWrite(PIN_LED_ROJO, encendido);
  } else {
    digitalWrite(PIN_LED_VERDE, nivelActual < UMBRAL_AMARILLO);
    digitalWrite(PIN_LED_AMARILLO, nivelActual >= UMBRAL_AMARILLO && nivelActual < UMBRAL_ROJO);
    digitalWrite(PIN_LED_ROJO, nivelActual >= UMBRAL_ROJO);
  }
  digitalWrite(PIN_LED_AZUL, asignacionPendiente != 0);
}

bool horaUtc(char* destino, size_t largo) {
  time_t ahora = time(nullptr);
  if (ahora < HORA_VALIDA) return false;
  struct tm utc;
  gmtime_r(&ahora, &utc);
  strftime(destino, largo, "%Y-%m-%dT%H:%M:%SZ", &utc);
  return true;
}

double redondear(double valor, int decimales) {
  double factor = pow(10, decimales);
  return round(valor * factor) / factor;
}

// ---------- Ciclo de medición ----------
void medirYPublicar() {
  float distancia = medirDistancia();
  bool sinEco = distancia < 0;
  sensorConFalla = sinEco || distancia > ALTURA_CM + MARGEN_DISTANCIA_CM;
  nivelActual = sinEco ? 0 : calcularNivel(distancia);
  float bateria = leerBateria();

  Serial.printf("Basurero %d: distancia %.1f cm, nivel %.1f %%, batería %.2f V%s%s\n",
                BASURERO_ID, distancia, nivelActual, bateria,
                sinEco ? " (SENSOR SIN RESPUESTA)"
                       : (sensorConFalla ? " (DISTANCIA FUERA DE RANGO)" : ""),
                asignacionPendiente != 0 ? " [recolección pendiente]" : "");

  char ts[25];
  if (!horaUtc(ts, sizeof(ts))) {
    Serial.println("  sin publicar: esperando la hora NTP");
    return;
  }
  if (!mqtt.connected()) {
    Serial.println("  sin publicar: MQTT desconectado");
    return;
  }

  JsonDocument doc;
  doc["id"] = BASURERO_ID;
  doc["nivel_pct"] = redondear(nivelActual, 1);
  // Con falla se publica igual: el servidor rechaza la lectura y, a la 3.ª
  // seguida, avisa "sensor con falla". Callar haría que solo llegara
  // "sin comunicación". Sin eco se manda -1.
  doc["distancia_cm"] = redondear(distancia, 1);
  doc["bateria_v"] = redondear(bateria, 2);
  doc["ts"] = ts;
  char payload[160];
  serializeJson(doc, payload, sizeof(payload));

  bool ok = mqtt.publish(topico, payload);
  Serial.printf("  %s %s %s\n", ok ? "publicado en" : "FALLÓ publicar en", topico, payload);
}

void setup() {
  Serial.begin(115200);
  pinMode(PIN_TRIG, OUTPUT);
  pinMode(PIN_ECHO, INPUT);
  pinMode(PIN_LED_VERDE, OUTPUT);
  pinMode(PIN_LED_AMARILLO, OUTPUT);
  pinMode(PIN_LED_ROJO, OUTPUT);
  pinMode(PIN_LED_AZUL, OUTPUT);
  analogReadResolution(12);

  snprintf(topico, sizeof(topico), "%s/basurero/%d/nivel", MQTT_PREFIJO, BASURERO_ID);
  snprintf(topicoRecoleccion, sizeof(topicoRecoleccion), "%s/basurero/%d/recoleccion",
           MQTT_PREFIJO, BASURERO_ID);
  snprintf(topicoCancelacion, sizeof(topicoCancelacion), "%s/basurero/%d/cancelacion",
           MQTT_PREFIJO, BASURERO_ID);
  Serial.printf("Ciudad Limpia - basurero %d (altura %.0f cm), tópico %s\n",
                BASURERO_ID, ALTURA_CM, topico);

  WiFi.mode(WIFI_STA);
  mqtt.setServer(MQTT_HOST, MQTT_PUERTO);
  mqtt.setCallback(recibirOrden);
  mqtt.setSocketTimeout(5);  // que un broker caído no frene el ciclo mucho tiempo
}

void loop() {
  asegurarWifi();
  if (WiFi.status() == WL_CONNECTED) {
    asegurarMqtt();
    mqtt.loop();
  }
  // Se mide aunque no haya red: los LEDs siguen mostrando el nivel.
  if (ultimaMedicion == 0 || millis() - ultimaMedicion >= INTERVALO_MS) {
    ultimaMedicion = millis();
    medirYPublicar();
  }
  actualizarLeds();
  delay(10);
}
