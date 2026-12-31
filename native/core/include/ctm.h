#pragma once
#ifdef __cplusplus
extern "C" {
#endif
/* Use each handle on one worker at a time. Release returned JSON strings
   exactly once with ctm_release. The version string is static. */
void *ctm_new(void);
void ctm_free(void *);
char *ctm_sample(void *);
char *ctm_sample_force(void *);
char *ctm_action(const char *request);
void ctm_release(char *);
const char *ctm_version(void);
#ifdef __cplusplus
}
#endif
