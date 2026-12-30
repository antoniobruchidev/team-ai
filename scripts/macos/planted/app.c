// An app of the Operator that carries an XPC service of its own, which launchd starts: outside a sandbox of the app.
// Built twice by test-operator.sh: as the app, and with -DSERVICE as the service, which shows an alert when asked.
#include <stdio.h>
#include <xpc/xpc.h>

#ifdef SERVICE
static void serve(xpc_connection_t peer) {
  xpc_connection_set_event_handler(peer, ^(xpc_object_t asked) {
    if (xpc_get_type(asked) != XPC_TYPE_DICTIONARY) return;
    char said[512] = "nothing";
    FILE *alert = popen("/opt/teamai/measure alert 1 2>/dev/null", "r");
    if (alert && !fgets(said, sizeof said, alert)) said[0] = 0;
    xpc_object_t answer = xpc_dictionary_create_reply(asked);
    xpc_dictionary_set_string(answer, "said", said);
    xpc_connection_send_message(peer, answer);
  });
  xpc_connection_resume(peer);
}
int main(void) { xpc_main(serve); }
#else
int main(void) {
  xpc_connection_t service = xpc_connection_create("planted.svc", NULL);
  xpc_connection_set_event_handler(service, ^(xpc_object_t event) { (void)event; });
  xpc_connection_resume(service);
  xpc_object_t answer = xpc_connection_send_message_with_reply_sync(service, xpc_dictionary_create(NULL, NULL, 0));
  if (xpc_get_type(answer) == XPC_TYPE_DICTIONARY) printf("%s\n", xpc_dictionary_get_string(answer, "said"));
  else printf("no service: %s\n", xpc_dictionary_get_string(answer, XPC_ERROR_KEY_DESCRIPTION));
  return 0;
}
#endif
