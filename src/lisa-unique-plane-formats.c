#include <dlfcn.h>
#include <errno.h>
#include <stdint.h>
#include <xf86drmMode.h>

/* Normalize duplicate FourCCs from the stock MSM driver's legacy plane list. */
drmModePlanePtr drmModeGetPlane(int fd, uint32_t plane_id)
{
    typedef drmModePlanePtr (*get_plane_fn)(int, uint32_t);
    get_plane_fn get_plane = (get_plane_fn)dlsym(RTLD_NEXT, "drmModeGetPlane");
    if (!get_plane) {
        errno = ENOSYS;
        return 0;
    }

    drmModePlanePtr plane = get_plane(fd, plane_id);
    if (!plane || !plane->formats)
        return plane;

    uint32_t unique = 0;
    for (uint32_t i = 0; i < plane->count_formats; ++i) {
        uint32_t format = plane->formats[i];
        uint32_t j = 0;
        while (j < unique && plane->formats[j] != format)
            ++j;
        if (j == unique)
            plane->formats[unique++] = format;
    }
    plane->count_formats = unique;
    return plane;
}
