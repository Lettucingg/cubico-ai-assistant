# Desplegar Cúbico desde el celular

El flujo manual se ejecuta solo desde main, en el entorno production, y envía al VPS la revisión exacta de esa ejecución. No debe habilitarse hasta completar la configuración del VPS.

1. Configurar en GitHub el entorno production, restringido a main, con aprobación de despliegue si el plan lo permite; exigir pruebas en main antes de integrar cambios. Configurar la variable CUBICO_DEPLOY_HOST y los secretos CUBICO_DEPLOY_KEY y CUBICO_DEPLOY_KNOWN_HOSTS. Verificar la clave pública del servidor por un canal de confianza antes de guardarla; no aceptar una clave descubierta durante la conexión.
2. En el VPS, instalar un comando fijo con una cuenta dedicada sin acceso administrativo general. Atar la llave exclusivamente a ese comando con `restrict,command="…"`. El comando debe aceptar solo `deploy <sha de 40 caracteres>`, comprobar que corresponde a una revisión aprobada de origin/main y rechazar revisiones antiguas o repositorios con cambios locales. No ejecutar el texto recibido como código.
3. El comando del VPS debe guardar la revisión anterior, actualizar y reiniciar exclusivamente Cúbico, verificar la salud del proceso y restaurar la revisión anterior si falla. Probar esos pasos con acceso al VPS antes de activar el flujo; este PR no instala el comando remoto.
4. Desde Safari o Chrome en el celular: GitHub → Actions → Desplegar Cúbico → Run workflow, rama main. Revisar el resultado. Confirmar en el panel antes de marcarlo en producción.
