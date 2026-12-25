/* swapcap.so: LD_PRELOAD frame capture + FPS log at glXSwapBuffers / eglSwapBuffers.
 * Per swap: count FPS into $SWAPCAP_DIR/fps.log once a second.
 * While $SWAPCAP_DIR/on exists: blit the back buffer into a WxH FBO (ring of 3),
 * read back the one from 2 captures ago, append RGBA (bottom-up) to frames.raw,
 * and its blit time to frames.ts. W H from SWAPCAP_W/SWAPCAP_H (default 640x360).
 * dlopen("libGL*"/"libEGL*") returns this library, so dlsym on that handle hits our hooks.
 * cc -O2 -shared -fPIC -o swapcap.so swapcap.c -ldl -lGL -lEGL
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <fcntl.h>
#include <GL/gl.h>
#include <GL/glx.h>
#include <EGL/egl.h>

#ifndef GL_READ_FRAMEBUFFER
#define GL_READ_FRAMEBUFFER 0x8CA8
#define GL_DRAW_FRAMEBUFFER 0x8CA9
#define GL_READ_FRAMEBUFFER_BINDING 0x8CAA
#define GL_DRAW_FRAMEBUFFER_BINDING 0x8CA6
#define GL_FRAMEBUFFER 0x8D40
#define GL_RENDERBUFFER 0x8D41
#define GL_COLOR_ATTACHMENT0 0x8CE0
#define GL_RENDERBUFFER_BINDING 0x8CA7
#endif
#define GL_PIXEL_PACK_BUFFER_ 0x88EB
#define GL_PIXEL_PACK_BUFFER_BINDING_ 0x88ED
#define GL_FRAMEBUFFER_SRGB_ 0x8DB9
#define GL_RASTERIZER_DISCARD_ 0x8C89

typedef void (*PFN_gen)(GLsizei, GLuint *);
typedef void (*PFN_bind)(GLenum, GLuint);
typedef void (*PFN_rbs)(GLenum, GLenum, GLsizei, GLsizei);
typedef void (*PFN_fbrb)(GLenum, GLenum, GLenum, GLuint);
typedef void (*PFN_blit)(GLint, GLint, GLint, GLint, GLint, GLint, GLint, GLint, GLbitfield, GLenum);

static PFN_gen pGenFramebuffers, pGenRenderbuffers;
static PFN_bind pBindFramebuffer, pBindRenderbuffer, pBindBuffer;
static PFN_rbs pRenderbufferStorage;
static PFN_fbrb pFramebufferRenderbuffer;
static PFN_blit pBlitFramebuffer;

static const char *dir;
static int W = 640, H = 360, EVERY = 1;
static long nswap;
static void *ctx0;
static int disabled, ready;
static GLuint fbo[3], rb[3];
static double ts[3];
static long ncap;
static int fdraw = -1, fdts = -1;
static unsigned char *buf;
static double fps_t0;
static long fps_n, fps_cap;

static double now(void)
{
	struct timespec t;
	clock_gettime(CLOCK_MONOTONIC, &t);
	return t.tv_sec + t.tv_nsec * 1e-9;
}

static void *(*real_dlopen)(const char *, int);
static void *self_handle(void)
{
	Dl_info i;
	if (!dladdr((void *)self_handle, &i))
		return NULL;
	return real_dlopen(i.dli_fname, RTLD_NOW | RTLD_NOLOAD);
}

void *dlopen(const char *f, int flags)
{
	if (!real_dlopen)
		real_dlopen = dlsym(RTLD_NEXT, "dlopen");
	void *h = real_dlopen(f, flags);
	if (h && f) {
		const char *b = strrchr(f, '/');
		b = b ? b + 1 : f;
		if (!strncmp(b, "libGL.so", 8) || !strncmp(b, "libEGL.so", 9)) {
			void *s = self_handle();
			if (s)
				return s;
		}
	}
	return h;
}

static void fps_tick(void)
{
	double t = now();
	if (!fps_t0) {
		fps_t0 = t;
		return;
	}
	fps_n++;
	if (t - fps_t0 >= 1.0) {
		char p[512], l[128];
		snprintf(p, sizeof p, "%s/fps.log", dir);
		int fd = open(p, O_WRONLY | O_CREAT | O_APPEND, 0644);
		if (fd >= 0) {
			int n = snprintf(l, sizeof l, "%.3f %.2f %ld\n", t, fps_n / (t - fps_t0), fps_cap);
			if (write(fd, l, n) < 0) {}
			close(fd);
		}
		fps_t0 = t;
		fps_n = 0;
		fps_cap = 0;
	}
}

static void *gpa(const char *n)
{
	return (void *)glXGetProcAddressARB((const GLubyte *)n);
}

static int setup(void)
{
	pGenFramebuffers = gpa("glGenFramebuffers");
	pGenRenderbuffers = gpa("glGenRenderbuffers");
	pBindFramebuffer = gpa("glBindFramebuffer");
	pBindRenderbuffer = gpa("glBindRenderbuffer");
	pBindBuffer = gpa("glBindBuffer");
	pRenderbufferStorage = gpa("glRenderbufferStorage");
	pFramebufferRenderbuffer = gpa("glFramebufferRenderbuffer");
	pBlitFramebuffer = gpa("glBlitFramebuffer");
	if (!pGenFramebuffers || !pBlitFramebuffer || !pRenderbufferStorage)
		return -1;
	GLint orb, ofb;
	glGetIntegerv(GL_RENDERBUFFER_BINDING, &orb);
	glGetIntegerv(GL_DRAW_FRAMEBUFFER_BINDING, &ofb);
	pGenFramebuffers(3, fbo);
	pGenRenderbuffers(3, rb);
	for (int i = 0; i < 3; i++) {
		pBindRenderbuffer(GL_RENDERBUFFER, rb[i]);
		pRenderbufferStorage(GL_RENDERBUFFER, GL_RGBA8, W, H);
		pBindFramebuffer(GL_DRAW_FRAMEBUFFER, fbo[i]);
		pFramebufferRenderbuffer(GL_DRAW_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_RENDERBUFFER, rb[i]);
	}
	pBindRenderbuffer(GL_RENDERBUFFER, orb);
	pBindFramebuffer(GL_DRAW_FRAMEBUFFER, ofb);
	buf = malloc((size_t)W * H * 4);
	char p[512];
	snprintf(p, sizeof p, "%s/frames.raw", dir);
	fdraw = open(p, O_WRONLY | O_CREAT | O_TRUNC, 0644);
	snprintf(p, sizeof p, "%s/frames.ts", dir);
	fdts = open(p, O_WRONLY | O_CREAT | O_TRUNC, 0644);
	if (glGetError() != GL_NO_ERROR || !buf || fdraw < 0)
		return -1;
	return 0;
}

static void capture(int sw, int sh)
{
	char p[512];
	snprintf(p, sizeof p, "%s/on", dir);
	if (access(p, F_OK))
		return;
	if (nswap++ % EVERY)
		return;
	if (!ready) {
		if (setup()) {
			disabled = 1;
			fprintf(stderr, "swapcap: setup failed, off\n");
			return;
		}
		ready = 1;
	}
	while (glGetError() != GL_NO_ERROR) {}
	GLint rfb, dfb, pbo, pal, prl, psr, psp;
	GLboolean sc = glIsEnabled(GL_SCISSOR_TEST);
	GLboolean srgb = glIsEnabled(GL_FRAMEBUFFER_SRGB_);
	while (glGetError() != GL_NO_ERROR) {} /* SRGB enum may be unknown */
	glGetIntegerv(GL_READ_FRAMEBUFFER_BINDING, &rfb);
	glGetIntegerv(GL_DRAW_FRAMEBUFFER_BINDING, &dfb);
	glGetIntegerv(GL_PIXEL_PACK_BUFFER_BINDING_, &pbo);
	glGetIntegerv(GL_PACK_ALIGNMENT, &pal);
	glGetIntegerv(GL_PACK_ROW_LENGTH, &prl);
	glGetIntegerv(GL_PACK_SKIP_ROWS, &psr);
	glGetIntegerv(GL_PACK_SKIP_PIXELS, &psp);
	if (sc)
		glDisable(GL_SCISSOR_TEST);
	if (srgb)
		glDisable(GL_FRAMEBUFFER_SRGB_);
	int s = ncap % 3;
	pBindFramebuffer(GL_READ_FRAMEBUFFER, 0);
	pBindFramebuffer(GL_DRAW_FRAMEBUFFER, fbo[s]);
	pBlitFramebuffer(0, 0, sw, sh, 0, 0, W, H, GL_COLOR_BUFFER_BIT, GL_LINEAR);
	ts[s] = now();
	if (ncap >= 2) {
		int o = (ncap - 2) % 3;
		pBindFramebuffer(GL_READ_FRAMEBUFFER, fbo[o]);
		if (pbo)
			pBindBuffer(GL_PIXEL_PACK_BUFFER_, 0);
		glPixelStorei(GL_PACK_ALIGNMENT, 4);
		glPixelStorei(GL_PACK_ROW_LENGTH, 0);
		glPixelStorei(GL_PACK_SKIP_ROWS, 0);
		glPixelStorei(GL_PACK_SKIP_PIXELS, 0);
		glReadPixels(0, 0, W, H, GL_RGBA, GL_UNSIGNED_BYTE, buf);
		if (write(fdraw, buf, (size_t)W * H * 4) < 0) {}
		char l[64];
		int n = snprintf(l, sizeof l, "%.4f\n", ts[o]);
		if (write(fdts, l, n) < 0) {}
		if (pbo)
			pBindBuffer(GL_PIXEL_PACK_BUFFER_, pbo);
		glPixelStorei(GL_PACK_ALIGNMENT, pal);
		glPixelStorei(GL_PACK_ROW_LENGTH, prl);
		glPixelStorei(GL_PACK_SKIP_ROWS, psr);
		glPixelStorei(GL_PACK_SKIP_PIXELS, psp);
	}
	pBindFramebuffer(GL_READ_FRAMEBUFFER, rfb);
	pBindFramebuffer(GL_DRAW_FRAMEBUFFER, dfb);
	if (sc)
		glEnable(GL_SCISSOR_TEST);
	if (srgb)
		glEnable(GL_FRAMEBUFFER_SRGB_);
	GLenum e = glGetError();
	if (e != GL_NO_ERROR) {
		fprintf(stderr, "swapcap: GL error 0x%x, off\n", e);
		disabled = 1;
		return;
	}
	ncap++;
	fps_cap++;
}

/* SWAPCAP_GLADFIX=1: STK 1.4's glad loads core 3.2/3.3 entry points only on a 3.2/3.3
 * context, then calls glVertexAttribDivisor because ARB_instanced_arrays is listed.
 * Fill those NULL pointers with the same functions under their core names. */
static int gladfix_done;
static void gladfix(void)
{
	static const char *n[] = { "glVertexAttribDivisor", "glDrawElementsInstancedBaseVertex",
				   "glDrawElementsBaseVertex", "glDrawRangeElementsBaseVertex" };
	int left = 0;
	for (unsigned i = 0; i < sizeof n / sizeof n[0]; i++) {
		char g[96];
		snprintf(g, sizeof g, "glad_%s", n[i]);
		void **p = dlsym(RTLD_DEFAULT, g);
		if (!p)
			continue;
		if (!*p) {
			*p = gpa(n[i]);
			fprintf(stderr, "swapcap: gladfix %s -> %p\n", n[i], *p);
		}
		if (!*p)
			left = 1;
	}
	gladfix_done = !left;
}

static void pre_swap(void *ctx, int w, int h)
{
	if (!gladfix_done && getenv("SWAPCAP_GLADFIX"))
		gladfix();
	if (!dir) {
		dir = getenv("SWAPCAP_DIR");
		if (!dir)
			dir = "/tmp/cap";
		if (getenv("SWAPCAP_W"))
			W = atoi(getenv("SWAPCAP_W"));
		if (getenv("SWAPCAP_H"))
			H = atoi(getenv("SWAPCAP_H"));
		if (getenv("SWAPCAP_EVERY"))
			EVERY = atoi(getenv("SWAPCAP_EVERY")) > 0 ? atoi(getenv("SWAPCAP_EVERY")) : 1;
	}
	if (!ctx0)
		ctx0 = ctx;
	if (ctx != ctx0)
		return;
	fps_tick();
	if (!disabled && w > 0 && h > 0)
		capture(w, h);
}

void glXSwapBuffers(Display *d, GLXDrawable dr)
{
	static void (*real)(Display *, GLXDrawable);
	if (!real)
		real = dlsym(RTLD_NEXT, "glXSwapBuffers");
	unsigned int w = 0, h = 0;
	glXQueryDrawable(d, dr, GLX_WIDTH, &w);
	glXQueryDrawable(d, dr, GLX_HEIGHT, &h);
	pre_swap(glXGetCurrentContext(), w, h);
	real(d, dr);
}

EGLBoolean eglSwapBuffers(EGLDisplay d, EGLSurface s)
{
	static EGLBoolean (*real)(EGLDisplay, EGLSurface);
	if (!real)
		real = dlsym(RTLD_NEXT, "eglSwapBuffers");
	EGLint w = 0, h = 0;
	eglQuerySurface(d, s, EGL_WIDTH, &w);
	eglQuerySurface(d, s, EGL_HEIGHT, &h);
	pre_swap(eglGetCurrentContext(), w, h);
	return real(d, s);
}

typedef EGLBoolean (*PFN_swd)(EGLDisplay, EGLSurface, const EGLint *, EGLint);
static PFN_swd real_swd_ext, real_swd_khr;
static void pre_egl(EGLDisplay d, EGLSurface s)
{
	EGLint w = 0, h = 0;
	eglQuerySurface(d, s, EGL_WIDTH, &w);
	eglQuerySurface(d, s, EGL_HEIGHT, &h);
	pre_swap(eglGetCurrentContext(), w, h);
}
static EGLBoolean swd_ext(EGLDisplay d, EGLSurface s, const EGLint *r, EGLint n)
{
	pre_egl(d, s);
	return real_swd_ext(d, s, r, n);
}
static EGLBoolean swd_khr(EGLDisplay d, EGLSurface s, const EGLint *r, EGLint n)
{
	pre_egl(d, s);
	return real_swd_khr(d, s, r, n);
}

__GLXextFuncPtr glXGetProcAddressARB(const GLubyte *n)
{
	static __GLXextFuncPtr (*real)(const GLubyte *);
	if (!real)
		real = dlsym(RTLD_NEXT, "glXGetProcAddressARB");
	if (!strcmp((const char *)n, "glXSwapBuffers"))
		return (__GLXextFuncPtr)glXSwapBuffers;
	return real(n);
}

__GLXextFuncPtr glXGetProcAddress(const GLubyte *n)
{
	return glXGetProcAddressARB(n);
}

__eglMustCastToProperFunctionPointerType eglGetProcAddress(const char *n)
{
	static __eglMustCastToProperFunctionPointerType (*real)(const char *);
	if (!real)
		real = dlsym(RTLD_NEXT, "eglGetProcAddress");
	if (!strcmp(n, "eglSwapBuffers"))
		return (__eglMustCastToProperFunctionPointerType)eglSwapBuffers;
	if (!strcmp(n, "eglSwapBuffersWithDamageEXT")) {
		real_swd_ext = (PFN_swd)real(n);
		return real_swd_ext ? (__eglMustCastToProperFunctionPointerType)swd_ext : NULL;
	}
	if (!strcmp(n, "eglSwapBuffersWithDamageKHR")) {
		real_swd_khr = (PFN_swd)real(n);
		return real_swd_khr ? (__eglMustCastToProperFunctionPointerType)swd_khr : NULL;
	}
	return real(n);
}
