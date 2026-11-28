import com.intellij.openapi.util.Disposer
import com.intellij.psi.PsiErrorElement
import com.intellij.psi.util.PsiTreeUtil
import org.jetbrains.kotlin.cli.jvm.compiler.EnvironmentConfigFiles
import org.jetbrains.kotlin.cli.jvm.compiler.KotlinCoreEnvironment
import org.jetbrains.kotlin.config.CompilerConfiguration
import org.jetbrains.kotlin.psi.KtPsiFactory
import org.jetbrains.kotlin.psi.KtNamedDeclaration
import org.jetbrains.kotlin.psi.KtNamedFunction
import org.jetbrains.kotlin.psi.KtClassOrObject
import java.io.File

// Operator-controlled compiler PSI helper: parses source, never compiles or executes target.
fun main(args: Array<String>) {
    require(args.size in 1..16)
    val disposable = Disposer.newDisposable()
    try {
        val env = KotlinCoreEnvironment.createForProduction(disposable, CompilerConfiguration(), EnvironmentConfigFiles.JVM_CONFIG_FILES)
        val factory = KtPsiFactory(env.project, false)
        for (arg in args) {
            val file = File(arg)
            require(file.length() in 1..(2L * 1024 * 1024))
            val text = file.readText(Charsets.UTF_8)
            val psi = factory.createFile(file.name, text)
            val errors = PsiTreeUtil.collectElementsOfType(psi, PsiErrorElement::class.java)
            val defs = PsiTreeUtil.collectElementsOfType(psi, KtNamedDeclaration::class.java).filter { it is KtNamedFunction || it is KtClassOrObject }
            val starts = mutableListOf(0)
            for (i in text.indices) if (text[i] == '\n') starts.add(i+1)
            fun line(offset: Int): Int {
                val n = starts.binarySearch(offset.coerceIn(0, text.length))
                return if (n >= 0) n+1 else -n-1
            }
            println("FILE\t"+file.name+"\t"+errors.size+"\t"+defs.size)
            for (error in errors.take(32)) println("ERROR\t"+line(error.textOffset)+"\t"+error.textOffset)
            for (decl in defs.take(2048)) {
                val name = decl.name ?: continue
                if (!name.matches(Regex("[A-Za-z_][A-Za-z0-9_]{0,127}"))) continue
                val range = decl.textRange
                println("DEF\t"+name+"\t"+line(range.startOffset)+"\t"+line((range.endOffset-1).coerceAtLeast(range.startOffset)))
            }
        }
    } finally { Disposer.dispose(disposable) }
}
